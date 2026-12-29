"""
What each role may do, as one table. Pure code: no database, no files.

The role is stored in the `members` table that backend/sharing.py keeps beside the users. A role only opens a door:
limits on one account (daily messages, uploads, code), whose chat it is, and the consent a guest must give before
the owner may read along are still checked where they are today.

  owner    the person whose computer this is
  member   a full account the owner trusts, without control over the host
  guest    joined with an invite, and sees nothing of the machine
  auditor  reads the audit log and the server's settings. No chats, no documents, and changes only their own account
"""

from __future__ import annotations

_OWN_ACCOUNT = {
    "account.use",  # sign out, own profile, password and devices, and what the server does with one's data
}
_CHAT = {
    "chat.use",  # one's own chats, jobs and projects
    "documents.use",  # one's own uploads and generated files
    "models.read",
}
_MACHINE = {
    "models.load",  # models that are already on this computer
    "system.read",  # graphics card and network checks
    "voice.use",  # speak instead of typing, where the owner has switched it on
    "web.use",  # propose and approve web searches, where that feature exists
}
_HOST = {
    "audit.read",
    "backup.create",
    "backup.restore",
    "host.read",  # the dashboard: members, invites, queue and usage
    "invites.manage",
    "members.manage",
    "members.read_chats",  # of a guest who agreed to it
    "models.download",  # the one thing that goes to the internet
    "retention.manage",
    "settings.manage",
    "settings.read",
    "tools.manage",  # tools, their grants, outside servers and the emergency stop
    "web.switch",
}

ROLES: dict[str, frozenset[str]] = {
    "owner": frozenset(_OWN_ACCOUNT | _CHAT | _MACHINE | _HOST),
    "member": frozenset(_OWN_ACCOUNT | _CHAT | _MACHINE | {"account.delete"}),
    "guest": frozenset(_OWN_ACCOUNT | _CHAT | {"account.delete"}),
    "auditor": frozenset(_OWN_ACCOUNT | {"account.delete", "audit.read", "settings.read"}),
}  # The owner has no "account.delete": a server without an owner could not be managed any more.

ACTIONS = frozenset().union(*ROLES.values())


def role_allows(role: str, action: str) -> bool:
    """False for every role and every action that is not in the table, spelled exactly."""
    return isinstance(role, str) and isinstance(action, str) and action in ROLES.get(role, frozenset())
