"""The table of roles, and a check of every API route against what the server allows today."""

import pytest

from backend import api
from backend.contracts import Capability
from backend.roles import ACTIONS, ROLES, role_allows

PUBLIC = "public"  # before signing in
CONTROL = "control token"  # the tray icon, checked by its own token

# Every route and the action it needs. routes_web.py answers 404 to guests, so that they do not learn of it.
ROUTES = {
    "GET /api/health": PUBLIC,
    "GET /auth/status": PUBLIC,
    "POST /auth/login": PUBLIC,
    "POST /auth/signup": PUBLIC,
    "GET /auth/me": PUBLIC,
    "POST /auth/pair": PUBLIC,
    "GET /auth/invite/{code}": PUBLIC,
    "POST /auth/join": PUBLIC,
    "GET /app/android": PUBLIC,
    "GET /app/info": PUBLIC,
    "GET /local/status": CONTROL,
    "POST /local/sharing": CONTROL,
    "POST /auth/logout": "account.use",
    "POST /pair/start": "account.use",
    "GET /me/access": "account.use",
    "POST /me/consent": "account.use",
    "GET /privacy": "account.use",
    "GET /auth/devices": "account.use",
    "DELETE /auth/devices/{device_id}": "account.use",
    "GET /users/me/settings": "account.use",
    "PATCH /users/me/settings": "account.use",
    "POST /users/me/password": "account.use",
    "DELETE /me": "account.delete",
    "GET /sessions": "chat.use",
    "POST /sessions/new": "chat.use",
    "POST /jobs": "chat.use",
    "GET /jobs": "chat.use",
    "GET /jobs/{job_id}": "chat.use",
    "POST /jobs/{job_id}/cancel": "chat.use",
    "GET /jobs/{job_id}/events": "chat.use",
    "POST /chat": "chat.use",
    "GET /history/{session_id}": "chat.use",
    "GET /projects": "chat.use",
    "POST /projects": "chat.use",
    "GET /artifacts/{session_id}": "documents.use",
    "GET /download/{session_id}/{file_name}": "documents.use",
    "GET /models/list": "models.read",
    "GET /models/roles": "models.read",
    "GET /models/presets": "models.load",
    "GET /models/downloaded": "models.load",
    "POST /models/load": "models.load",
    "GET /models/search": "models.download",
    "GET /models/files": "models.download",
    "POST /models/download": "models.download",
    "POST /models/download/cancel/{dl_id}": "models.download",
    "GET /models/download/progress/{dl_id}": "models.download",
    "POST /models/pull": "models.download",
    "GET /system/gpu": "system.read",
    "GET /sentry/status": "system.read",
    "GET /admin/store/retention": "retention.manage",
    "PATCH /admin/store/retention": "retention.manage",
    "POST /admin/store/retention/purge": "retention.manage",
    "GET /admin/store/audit": "audit.read",
    "GET /admin/store/backups": "backup.create",
    "POST /admin/store/backups": "backup.create",
    "GET /admin/store/backups/{name}": "backup.create",
    "POST /admin/store/backups/{name}/unpack": "backup.restore",
    "GET /admin/setup": "settings.manage",
    "POST /admin/setup/database/postgresql": "settings.manage",
    "POST /admin/setup/database/sqlite": "settings.manage",
    "DELETE /admin/setup/database/old-copy": "settings.manage",
    "POST /admin/setup/code": "settings.manage",
    "POST /admin/setup/languages/{language}": "settings.manage",
    "POST /admin/setup/voice": "settings.manage",
    "GET /admin/setup/mode": "settings.manage",
    "POST /admin/setup/mode": "settings.manage",
    "GET /voice": "voice.use",
    "POST /voice/text": "voice.use",
    "GET /admin/proof": "host.read",
    "POST /admin/proof/self-test": "tools.manage",
    "GET /admin/proof/report": "host.read",
    "GET /admin/overview": "host.read",
    "PATCH /admin/settings": "settings.manage",
    "GET /admin/invites": "invites.manage",
    "POST /admin/invites": "invites.manage",
    "DELETE /admin/invites/{invite_id}": "invites.manage",
    "PATCH /admin/members/{username}": "members.manage",
    "DELETE /admin/members/{username}": "members.manage",
    "GET /admin/members/{username}/sessions": "members.read_chats",
    "GET /admin/members/{username}/history/{session_id}": "members.read_chats",
    "GET /tools/status": "tools.manage",
    "POST /tools/stop": "tools.manage",
    "POST /tools/resume": "tools.manage",
    "GET /tools": "tools.manage",
    "GET /tools/desktop": "tools.manage",
    "POST /tools/desktop/allow": "tools.manage",
    "POST /tools/desktop/forbid": "tools.manage",
    "POST /tools/desktop/decide": "tools.manage",
    "POST /tools/desktop/switch": "tools.manage",
    "POST /tools/grants": "tools.manage",
    "POST /tools/grants/revoke": "tools.manage",
    "POST /tools/servers": "tools.manage",
    "GET /tools/servers/{server}/review": "tools.manage",
    "POST /tools/servers/{server}/approve": "tools.manage",
    "POST /tools/servers/{server}/inspect": "tools.manage",
    "POST /tools/servers/{server}/revoke": "tools.manage",
    "DELETE /tools/servers/{server}": "tools.manage",
    "POST /tools/servers/{server}/tools/{tool}/approve": "tools.manage",
    "POST /tools/servers/{server}/tools/{tool}/revoke": "tools.manage",
    "GET /web/status": "web.use",
    "POST /web/switch": "web.switch",
    "DELETE /web/switch": "web.switch",
    "GET /web/chats/{session_id}": "web.use",
    "POST /web/proposals": "web.use",
    "POST /web/proposals/{proposal_id}/approve": "web.use",
    "DELETE /web/proposals/{proposal_id}": "web.use",
    "GET /sandbox.html": PUBLIC,
    "GET /sandbox/state": "chat.use",
    "GET /sandbox/files/{session_id}/{name}": "chat.use",
    "POST /sandbox/violations": "chat.use",
    "POST /sandbox/allow": "chat.use",
    "GET /table-examples": "chat.use",
    "POST /table-examples": "chat.use",
    "DELETE /table-examples/{example_id}": "chat.use",
}
NEEDS_A_ROLE = {route: action for route, action in ROUTES.items() if action not in (PUBLIC, CONTROL)}


def test_every_route_is_in_the_table():
    # The web app's own pages and FastAPI's documentation are not part of the API.
    pages = {"/", "/{path:path}", "/assets", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
    routes = [route for entry in api.app.routes  # newer versions of FastAPI keep an included router as one entry
              for route in getattr(getattr(entry, "original_router", None), "routes", [entry])]
    found = {f"{method} {route.path}" for route in routes if route.path not in pages
             for method in route.methods - {"HEAD"}}
    assert found == set(ROUTES)
    assert set(NEEDS_A_ROLE.values()) <= ACTIONS
    for route in ROUTES:
        assert api._is_protected(route.split()[1]) == (route in NEEDS_A_ROLE), route


@pytest.mark.parametrize("role", ["owner", "member", "guest"])
def test_present_roles_keep_exactly_what_they_can_do_today(role):
    for route, action in NEEDS_A_ROLE.items():
        path = route.split()[1]
        today = (role == "owner" or not api._matches(path, api.OWNER_ONLY_PREFIXES)) \
            and (role != "guest" or not api._matches(path, api.NOT_FOR_GUESTS_PREFIXES)) \
            and (role != "guest" or not api._matches(path, ("/web",))) \
            and (role == "owner" or path != "/web/switch") \
            and not (role == "owner" and route == "DELETE /me")
        assert role_allows(role, action) == today, route


def test_an_auditor_reads_the_log_and_the_settings_and_nothing_of_others():
    assert ROLES["auditor"] == {"account.use", "account.delete", "audit.read", "settings.read"}
    assert {route for route, action in NEEDS_A_ROLE.items() if role_allows("auditor", action)} == {
        route for route, action in NEEDS_A_ROLE.items() if action.startswith("account.")} | {"GET /admin/store/audit"}


def test_only_the_owner_controls_the_host():
    for action in ("backup.create", "backup.restore", "retention.manage", "settings.manage", "members.manage"):
        assert [role for role in ROLES if role_allows(role, action)] == ["owner"]
    assert [role for role in ROLES if role_allows(role, "audit.read")] == ["owner", "auditor"]


@pytest.mark.parametrize("role, action", [
    ("admin", "chat.use"), ("", "chat.use"), (None, "chat.use"), ("Owner", "chat.use"), ("owner ", "chat.use"),
    ("owner", "chat.delete_all"), ("owner", ""), ("owner", None), ("owner", "*"), ("owner", "chat"),
    (["owner"], "chat.use"), ("owner", ["chat.use"]), ("owner", Capability.READ)])
def test_everything_unknown_is_refused(role, action):
    assert role_allows(role, action) is False
