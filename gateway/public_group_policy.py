"""Tool policy for WhatsApp groups that use the full agent pipeline.

Allowlisted groups (``whatsapp.public_group_agent_access: true``) share one
agent with every member, so they must not reach the host, the owner's private
state, or anything that outlives the session. This module turns the configured
``whatsapp.public_group_toolsets`` into a safe ``enabled_toolsets`` list.
"""

from __future__ import annotations

import logging
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

READONLY_SKILLS_TOOLSET = "skills_readonly"

DEFAULT_PUBLIC_GROUP_TOOLSETS = (
    "web",
    "image_gen",
    "tts",
    "skills",
    "todo",
    "clarify",
    "delegation",
)

# Tools a group member must never reach, whatever the config says.
FORBIDDEN_PUBLIC_GROUP_TOOLS = frozenset({
    # Host shell, processes, and files.
    "terminal", "process", "read_terminal", "close_terminal",
    "read_file", "write_file", "patch", "search_files",
    "execute_code", "computer_use",
    # Local Chromium can open file:// and localhost services.
    "browser_navigate", "browser_snapshot", "browser_click", "browser_type",
    "browser_scroll", "browser_back", "browser_press", "browser_get_images",
    "browser_vision", "browser_console", "browser_cdp", "browser_dialog",
    # Owner's private memory and DM history.
    "memory", "session_search",
    # Persistent side effects that run later with full tools.
    "cronjob", "skill_manage",
    "kanban_create", "kanban_link", "kanban_unblock", "kanban_comment",
    "kanban_complete", "kanban_block", "kanban_heartbeat",
    # Smart-home control.
    "ha_call_service",
    # Names used by newer upstream builds.
    "process_manage", "cronjob_manage", "browser_exec", "browser_vault",
})

# Whole tool families, so an upstream rename (cronjob -> cronjob_manage,
# browser_navigate -> browser_exec, ...) cannot silently reopen a hole.
FORBIDDEN_PUBLIC_GROUP_TOOL_PREFIXES = (
    "terminal", "process", "browser_", "cronjob", "kanban_", "ha_", "computer_",
    "memory", "session_search", "skill_manage", "execute_code",
    # The owner's phone: location, contacts, health, calendar, alarms.
    "mobile_",
)


def is_forbidden_public_group_tool(name: str) -> bool:
    return name in FORBIDDEN_PUBLIC_GROUP_TOOLS or name.startswith(FORBIDDEN_PUBLIC_GROUP_TOOL_PREFIXES)


def _ensure_readonly_skills_toolset() -> None:
    from tools.toolsets import TOOLSETS, create_custom_toolset

    if READONLY_SKILLS_TOOLSET not in TOOLSETS:
        create_custom_toolset(
            READONLY_SKILLS_TOOLSET,
            "Read-only skill access: list and view skills, no create/edit",
            tools=["skills_list", "skill_view"],
        )


def resolve_public_group_toolsets(requested: Optional[Iterable[str]]) -> list[str]:
    """Return the enabled toolsets for a public group session.

    ``skills`` maps to a read-only variant. Unknown toolsets and any toolset
    that resolves to a forbidden tool are dropped with a warning.
    """
    from tools.toolsets import resolve_toolset, validate_toolset

    _ensure_readonly_skills_toolset()
    names = [str(n).strip() for n in (requested or ()) if str(n).strip()]
    if not names:
        names = list(DEFAULT_PUBLIC_GROUP_TOOLSETS)

    allowed: set[str] = set()
    for name in names:
        if name == "skills":
            name = READONLY_SKILLS_TOOLSET
        if not validate_toolset(name):
            logger.warning("public group toolset %r is unknown; skipped", name)
            continue
        blocked = {tool for tool in resolve_toolset(name) if is_forbidden_public_group_tool(tool)}
        if blocked:
            logger.warning(
                "public group toolset %r grants forbidden tools (%s); skipped",
                name, ", ".join(sorted(blocked)),
            )
            continue
        allowed.add(name)
    return sorted(allowed)


class StrictToolsets(list):
    """An adapter toolset override the resolver may not add to (plugin, platform-native, MCP)."""

    strict = True


def source_is_restricted(runner, source) -> bool:
    """True when *source* is a public group run: no owner memory, no background review.

    Fails closed for group chats: if the adapter cannot be resolved, skipping memory and
    progress lines is the safe side.
    """
    try:
        adapter = runner._delivery_adapter_for(source)
    except (AttributeError, KeyError, LookupError, RuntimeError):
        logger.warning("public group check: adapter lookup failed", exc_info=True)
        return str(getattr(source, "chat_type", "") or "") in {"group", "forum"}
    restricts = getattr(adapter, "restricts_source", None)
    return bool(callable(restricts) and restricts(source) is True)


def harden_restricted_agent(agent) -> None:
    """Background skill/memory review would persist group content into the owner's state."""
    agent._memory_nudge_interval = 0
    agent._skill_nudge_interval = 0
