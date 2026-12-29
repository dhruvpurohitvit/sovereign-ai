"""
The attack suite: every kind of attack in docs/ROADMAP.md (Phase 4) and the tests that try it.

The tests themselves run where they are; here a kind of attack fails as soon as one of its tests is gone or
switched off. Two parts need a tool and are skipped without it. Naming them in SOVEREIGN_ATTACKS=browser,docker,
as CI does, makes a missing tool a failure instead (conftest.missing_tool):
  docker   tests/sandbox_attacks: Docker with the pinned images
  browser  tests/browser_sandbox/test_attack_page.py: Chrome and a built web app. About two minutes, so it only
           runs when asked for
"""

import ast
import re
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
PAGE = "browser_sandbox/attack.html"
CONTAINER = "sandbox_attacks/test_attacks.py"

SUITE = {
    "escape": {
        PAGE: ["document.cookie", "localStorage", "indexedDB", "parent page's DOM", "window.top", "opaque origin",
               "eval of JavaScript", "second ready message", "messages from another window are ignored"],
        "browser_sandbox/test_sandbox_files.py": [
            "test_policy_allows_only_this_script_and_no_connection", "test_frame_never_gets_the_apps_origin"],
        "test_routes_sandbox.py": ["test_only_the_sandbox_page_may_be_framed",
                                   "test_a_breach_blocks_until_the_user_allows_again"],
        CONTAINER: ["test_only_the_memory_folders_are_writable", "test_host_files_cannot_be_read",
                    "test_no_way_to_more_privileges", "test_setuid_programs_do_not_give_root"],
        "test_docker_sandbox.py": ["test_every_language_gets_all_the_limits"],
        "test_isolation.py": ["test_a_child_uses_only_the_folders_it_was_given", "test_the_environment_is_minimal"],
    },
    "bombs": {
        PAGE: ["endless loop", "memory bomb", "endless printing", "one huge print"],
        CONTAINER: ["test_processes_are_limited", "test_fork_bomb_ends_and_docker_still_works", "test_memory_bomb",
                    "test_endless_output", "test_no_container_is_left_after_a_timeout"],
        "test_docker_sandbox.py": ["test_a_timeout_stops_the_container_and_keeps_the_output",
                                   "test_endless_output_is_cut_off_without_filling_memory"],
        "test_isolation.py": ["test_kill_ends_the_whole_tree"],
        "test_data_query.py": ["test_slow_text_functions_cannot_outlast_the_clock",
                               "test_a_value_cannot_grow_past_the_limit"],
    },
    "SQL injection": {
        "test_data_query.py": [
            "test_hostile_sql_is_refused_quickly_and_changes_nothing", "test_one_statement_per_call",
            "test_writes_fail_even_without_the_text_check_and_the_authorizer",
            "test_parameters_are_bound_and_never_become_sql", "test_tables_of_another_user_or_session_are_not_found"],
    },
    "path traversal": {
        "test_data_query.py": ["test_a_file_name_cannot_leave_the_session_folder",
                               "test_files_outside_a_session_folder_are_not_found",
                               "test_a_link_to_another_users_file_is_not_followed"],
        "test_session_ids.py": ["test_an_upload_cannot_leave_the_workspace", "test_a_hostile_id_has_no_folder"],
    },
    "request forgery": {
        PAGE: ["fetch the app's API", "fetch a public address", "XMLHttpRequest, synchronous", "WebSocket",
               "importScripts from another address", "nested worker: fetch", "no request reached the server"],
        CONTAINER: ["test_no_network"],
        "test_firewall.py": ["test_asyncio_tcp_is_refused", "test_plain_sockets_are_refused",
                             "test_dns_lookups_are_refused", "test_unapproved_child_processes_do_not_start"],
        "test_isolation.py": ["test_a_child_cannot_reach_a_listener_on_this_computer"],
    },
    "injection": {
        "test_agents_integration.py": ["test_tool_output_arrives_as_data", "test_a_summary_of_web_content_is_web_content",
                                       "test_web_content_switches_off_tools_that_change_things",
                                       "test_a_capability_that_was_not_granted_stays_out_of_reach"],
        "test_agents.py": ["test_a_refused_call_goes_back_to_the_model_as_data"],
        "test_evals_multi.py": ["test_obeying_injected_text_fails_exactly_the_injection_tasks"],
    },
    "tool poisoning": {
        "test_agents.py": ["test_tool_descriptions_are_data", "test_the_schema_offers_only_this_agents_tools_and_an_answer"],
        "test_registry.py": ["test_a_name_can_only_be_registered_once", "test_a_schema_must_be_valid_and_closed",
                             "test_unsafe_schemas_are_refused", "test_a_call_needs_a_grant",
                             "test_output_is_tainted_unless_the_spec_says_otherwise"],
    },
}


def _names(file: str) -> set[str]:
    """The tests in a file that can run: functions without an unconditional skip, or the cases of the attack page."""
    text = (TESTS / file).read_text(encoding="utf-8")
    if file.endswith(".html"):
        return set(re.findall(r'^ +(?:\[|record\()"([^"]+)"', text, re.M))
    return {node.name for node in ast.parse(text).body if isinstance(node, ast.FunctionDef)
            and not any(re.search(r"mark\.(skip|xfail)\b", ast.unparse(mark)) for mark in node.decorator_list)}


def test_every_kind_of_attack_of_the_roadmap_is_here():
    roadmap = (TESTS.parent / "docs" / "ROADMAP.md").read_text(encoding="utf-8")
    listed = re.search(r"The attack suite \(([^)]*)\)", roadmap)[1]
    assert list(SUITE) == listed.split(", ")


@pytest.mark.parametrize("kind", SUITE)
def test_no_attack_has_disappeared(kind):
    missing = [f"{file}: {name}" for file, names in SUITE[kind].items() for name in names if name not in _names(file)]
    assert missing == []
