"""
Who may do what, decided by plain code and never by a model.

Pure functions: no files, no network, no database. The caller fetches the
grants and passes them in, so every rule here can be tested as a table.

Every rule fails closed. A profile that is not exactly Personal counts as
Confidential, and a capability or feature this module does not know is refused.
"""

from __future__ import annotations

from backend.contracts import Capability, Decision, Feature, Profile, ToolContext, ToolSpec

# Refused in Confidential, whatever was granted.
_NEVER_CONFIDENTIAL = frozenset({Capability.NETWORK, Capability.DESKTOP})

# A web page can carry instructions meant for the model. Once one is in the conversation, nothing that changes
# the computer may run, because the request to run it could come from the page.
_NEVER_WITH_WEB = frozenset({Capability.WRITE, Capability.EXECUTE, Capability.DESKTOP})


def parse_profile(text: str | None) -> Profile:
    """Read the setting. Anything missing, misspelled or unreadable is Confidential."""
    if isinstance(text, str) and text.strip().lower() == Profile.PERSONAL.value:
        return Profile.PERSONAL
    return Profile.CONFIDENTIAL


def feature_allowed(profile: Profile, feature: Feature) -> Decision:
    if not isinstance(feature, Feature):
        return Decision(False, "This feature is not known.")
    if profile != Profile.PERSONAL:
        return Decision(False, f"The Confidential profile turns off {_words(feature)}.")
    return Decision(True, f"The Personal profile allows {_words(feature)}.")


def tool_allowed(spec: ToolSpec, context: ToolContext, granted: frozenset[Capability]) -> Decision:
    """Every capability the tool declares must be granted, and none may be ruled out by the profile or web content."""
    needed = spec.capabilities
    if not needed:  # nothing to grant would mean allowed for everyone
        return Decision(False, "The tool does not declare what it needs access to.")
    # Capability is an Enum: the plain string "network" is not found in a set of members, so it would slip past below.
    if not all(isinstance(capability, Capability) for capability in needed):
        return Decision(False, "The tool declares a capability that is not known.")

    # Checked here as well as when a server starts, so that its description does not even reach the model.
    if spec.name.startswith("mcp.") and not feature_allowed(context.profile, Feature.THIRD_PARTY_MCP).allowed:
        return feature_allowed(context.profile, Feature.THIRD_PARTY_MCP)
    if context.profile != Profile.PERSONAL and needed & _NEVER_CONFIDENTIAL:
        return Decision(False, f"The Confidential profile never allows {_words(*needed & _NEVER_CONFIDENTIAL)} access.")
    if context.web_content_present and needed & _NEVER_WITH_WEB:
        return Decision(False, f"This conversation contains web content, so {_words(*needed & _NEVER_WITH_WEB)} "
                               "access is off.")
    if needed - granted:
        return Decision(False, f"You have not granted {_words(*needed - granted)} access to this tool.")
    return Decision(True, "Everything the tool needs is granted.")


def _words(*members: Capability | Feature) -> str:
    return " and ".join(sorted(member.value.replace("_", " ") for member in members))
