"""
Whether web search exists on this computer, and which service answers it. Read from the environment on every use.

    SOVEREIGN_PROFILE=personal     anything else, or nothing, is Confidential, where web search does not exist
    SOVEREIGN_WEB_SEARCH=1         a decision of its own, because the broker is not confined by the operating system
                                   yet: see threat 3 in docs/THREAT_MODEL.md
    SOVEREIGN_SEARCH_PROVIDER      the fields of `Provider` as JSON. No service has been chosen, so there is no default.
                                   "fixed" holds further parameters and may hold an API key: never commit it.
"""

from __future__ import annotations

import json
import os

from backend import policy
from backend.contracts import Feature, Profile
from backend.websearch import broker
from backend.websearch.service import Provider


def profile() -> Profile:
    return policy.parse_profile(os.getenv("SOVEREIGN_PROFILE"))


def enabled() -> bool:
    return policy.feature_allowed(profile(), Feature.WEB_SEARCH).allowed and os.getenv("SOVEREIGN_WEB_SEARCH") == "1"


def provider() -> Provider | None:
    """None when nothing usable is set up."""
    try:
        values = json.loads(os.getenv("SOVEREIGN_SEARCH_PROVIDER") or "null")
        fixed = tuple((str(name), str(value)) for name, value in values.pop("fixed", {}).items())
        found = Provider(**{**values, "results": tuple(values["results"])}, fixed=fixed)
        broker.check_url(f"https://{found.host}{found.path}")
        texts = (found.query_parameter, found.title, found.url, found.snippet, *found.results)
        return found if all(isinstance(text, str) and text for text in texts) else None
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError, broker.Refused):
        return None
