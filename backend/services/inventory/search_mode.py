# -*- coding: utf-8 -*-
"""Which inventory a customer property search uses, and when to search at all.

Live search is the default. The demo (SQLite) dataset is used only when the
deployment is explicitly set to ``PROPERTY_SEARCH_MODE=demo`` or the customer
asks for sample / demonstration properties. These helpers are deterministic so
the backend can enforce the rule without relying on the model's judgement.
"""

from __future__ import annotations

import re

LIVE = "live"
DEMO = "demo"

DEMO_LABEL = (
    "These are sample properties from the demonstration dataset, "
    "not verified live listings."
)


def search_mode() -> str:
    """The configured mode, read at call time so it can be changed in tests."""
    from backend import config

    return getattr(config, "PROPERTY_SEARCH_MODE", LIVE)


# "sample properties", "demo data", "show me the demonstration dataset" ...
_DEMO_ASK = re.compile(
    r"\b(?:sample|demo|demonstration|dummy)\b[^.?!\n]{0,40}"
    r"\b(?:propert\w*|listing\w*|data\w*|dataset|inventory|flats?|apartments?|homes?|houses?)\b"
    r"|\b(?:propert\w*|listing\w*|inventory)\b[^.?!\n]{0,20}"
    r"\b(?:sample|demo|demonstration)\b",
    re.IGNORECASE,
)


def customer_asked_for_demo(text: str) -> bool:
    return bool(text and _DEMO_ASK.search(text))


_NOUN = (
    r"(?:bhk|bedrooms?|apartments?|flats?|villas?|houses?|plots?|propert(?:y|ies)|"
    r"homes?|studios?|penthouses?|builder floors?|listings?)"
)
_VERB = (
    r"(?:look(?:ing)?\s+for|find|search|show|suggest|recommend|need|want|interested\s+in|"
    r"options?|available|list|get\s+me|any|buy(?:ing)?|rent(?:ing)?|browse|compare|"
    r"can\s+you\s+(?:get|give|help)|help\s+me\s+(?:find|get))"
)
_KNOWLEDGE = re.compile(
    r"^\s*(?:what|what's|whats|why|how|explain|define|tell\s+me\s+about|difference)\b"
    r".{0,80}\b(?:loan|emi|rera|stamp\s+duty|registration|gst|tax|interest|eligib\w*|"
    r"mortgage|agreement|process|documents?|subsid\w*)\b",
    re.IGNORECASE | re.DOTALL,
)
_NOUN_RE = re.compile(r"\b" + _NOUN + r"\b", re.IGNORECASE)
_VERB_RE = re.compile(r"\b" + _VERB + r"\b", re.IGNORECASE)
_BARE_BHK = re.compile(r"\b\d\s*-?\s*bhk\b.*\b(?:in|near|at|around)\b", re.IGNORECASE)
_NEAR_PLACE = re.compile(r"\b(?:propert\w*|homes?|flats?|apartments?)\b.*\bnear\b", re.IGNORECASE)
_CHANGE = re.compile(
    r"\b\d\s*-?\s*bhk\b|\b(?:under|below|above|over|upto|up\s+to|budget|lakhs?|lacs?|"
    r"crores?|cr|instead|change|switch|different|another|rather|cheaper|bigger)\b",
    re.IGNORECASE,
)
_PLACE = re.compile(r"\b(?:in|near|at|around)\s+[A-Za-z]{3,}", re.IGNORECASE)


def is_property_search_intent(text: str, *, prior_live_search: bool = False) -> bool:
    """Whether the message asks to find / compare / get suggestions for properties.

    Conservative: general real-estate questions ("what is RERA?") are not
    searches. A short follow-up that changes a requirement after a search
    counts as a new search.
    """
    if not text or not text.strip():
        return False
    if _KNOWLEDGE.search(text) and not re.search(
        r"\b(?:find|search|show|looking\s+for|suggest|recommend)\b", text, re.IGNORECASE
    ):
        return False
    if _NOUN_RE.search(text) and _VERB_RE.search(text):
        return True
    if _BARE_BHK.search(text) or _NEAR_PLACE.search(text):
        return True
    if prior_live_search and _CHANGE.search(text):
        return True
    return False


_MORE_RESULTS = re.compile(
    r"\b(?:show|see|give|get|load|fetch|bring)\b[^.?!]{0,20}\bmore\b"
    r"|\bmore\s+(?:results?|options?|listings?|properties|flats?|homes?|apartments?)\b"
    r"|\b(?:the\s+)?next\s+(?:page|results?|options?|listings?|properties|flats?|homes?|apartments?|ones)\b"
    r"|\bany\s+(?:more|other)(?:\s+(?:results?|options?|listings?|properties|flats?|homes?|apartments?))?\b",
    re.IGNORECASE,
)


def is_more_results_request(text: str) -> bool:
    """Whether the message asks to see more results of the search just shown."""
    return bool(text and _MORE_RESULTS.search(text))


def mentions_a_place(text: str) -> bool:
    return bool(text and _PLACE.search(text))
