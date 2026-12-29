"""The policy tables: every profile with every feature and every capability."""

import dataclasses

import pytest

from backend import policy
from backend.contracts import Capability, Feature, Profile, ToolContext, ToolSpec

C = Capability
ALL = frozenset(Capability)

# Written out in full, so that a new profile, feature or capability fails test_tables_are_complete until it is decided.
FEATURES = {
    (Profile.CONFIDENTIAL, Feature.WEB_SEARCH): False,
    (Profile.CONFIDENTIAL, Feature.PUBLIC_SHARING): False,
    (Profile.CONFIDENTIAL, Feature.THIRD_PARTY_MCP): False,
    (Profile.CONFIDENTIAL, Feature.VOICE): False,
    (Profile.CONFIDENTIAL, Feature.DESKTOP_TOOLS): False,
    (Profile.PERSONAL, Feature.WEB_SEARCH): True,
    (Profile.PERSONAL, Feature.PUBLIC_SHARING): True,
    (Profile.PERSONAL, Feature.THIRD_PARTY_MCP): True,
    (Profile.PERSONAL, Feature.VOICE): True,
    (Profile.PERSONAL, Feature.DESKTOP_TOOLS): True,
}

# (allowed when granted, allowed when granted and web content is present)
CAPABILITIES = {
    (Profile.CONFIDENTIAL, C.READ): (True, True),
    (Profile.CONFIDENTIAL, C.WRITE): (True, False),
    (Profile.CONFIDENTIAL, C.EXECUTE): (True, False),
    (Profile.CONFIDENTIAL, C.DESKTOP): (False, False),
    (Profile.CONFIDENTIAL, C.NETWORK): (False, False),
    (Profile.PERSONAL, C.READ): (True, True),
    (Profile.PERSONAL, C.WRITE): (True, False),
    (Profile.PERSONAL, C.EXECUTE): (True, False),
    (Profile.PERSONAL, C.DESKTOP): (True, False),
    (Profile.PERSONAL, C.NETWORK): (True, True),
}


def spec(*capabilities):
    return ToolSpec("tool", "", {}, frozenset(capabilities), handler=lambda context, arguments: None)


def context(profile=Profile.PERSONAL, web=False):
    return ToolContext("asha", "s1", profile, web)


def test_tables_are_complete():
    assert set(FEATURES) == {(profile, feature) for profile in Profile for feature in Feature}
    assert set(CAPABILITIES) == {(profile, capability) for profile in Profile for capability in Capability}


@pytest.mark.parametrize("profile, feature", FEATURES)
def test_feature_table(profile, feature):
    decision = policy.feature_allowed(profile, feature)
    assert decision.allowed is FEATURES[profile, feature]
    assert decision.reason


@pytest.mark.parametrize("web", [False, True])
@pytest.mark.parametrize("profile, capability", CAPABILITIES)
def test_capability_table(profile, capability, web):
    decision = policy.tool_allowed(spec(capability), context(profile, web), ALL)
    assert decision.allowed is CAPABILITIES[profile, capability][web]
    assert decision.reason


@pytest.mark.parametrize("profile", Profile)
@pytest.mark.parametrize("capability", Capability)
def test_nothing_is_allowed_without_a_grant(profile, capability):
    decision = policy.tool_allowed(spec(capability), context(profile), ALL - {capability})
    assert not decision.allowed and decision.reason


def test_every_capability_of_a_tool_is_needed():
    both = spec(C.READ, C.WRITE)
    assert not policy.tool_allowed(both, context(), frozenset({C.READ})).allowed
    assert not policy.tool_allowed(both, context(), frozenset({C.WRITE})).allowed
    assert policy.tool_allowed(both, context(), frozenset({C.READ, C.WRITE})).allowed


def test_one_forbidden_capability_refuses_the_whole_tool():
    assert not policy.tool_allowed(spec(C.READ, C.NETWORK), context(Profile.CONFIDENTIAL), ALL).allowed
    assert not policy.tool_allowed(spec(C.READ, C.WRITE), context(web=True), ALL).allowed


@pytest.mark.parametrize("profile", Profile)
def test_a_tool_without_capabilities_is_refused(profile):
    decision = policy.tool_allowed(spec(), context(profile), ALL)
    assert not decision.allowed and decision.reason


def test_unknown_values_are_refused():
    assert not policy.tool_allowed(spec("network"), context(Profile.CONFIDENTIAL), ALL | {"network"}).allowed
    assert not policy.feature_allowed(Profile.PERSONAL, "telepathy").allowed
    assert not policy.feature_allowed("admin", Feature.VOICE).allowed
    odd = dataclasses.replace(context(), profile="admin")
    assert not policy.tool_allowed(spec(C.NETWORK), odd, ALL).allowed


@pytest.mark.parametrize("text, profile", [
    ("personal", Profile.PERSONAL),
    (" Personal\n", Profile.PERSONAL),
    ("confidential", Profile.CONFIDENTIAL),
    ("", Profile.CONFIDENTIAL),
    (None, Profile.CONFIDENTIAL),
    ("personal2", Profile.CONFIDENTIAL),
    ("Profile.PERSONAL", Profile.CONFIDENTIAL),
    (1, Profile.CONFIDENTIAL),
])
def test_parse_profile(text, profile):
    assert policy.parse_profile(text) is profile
