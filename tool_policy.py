"""Request-level visibility of this plugin's LLM tools.

Filtering is read-only: it never calls Native, sends messages or writes the journal.
Visibility only narrows what the model may choose; every tool entry point still
re-checks authorization when it runs.
"""

import functools

from . import attachment_tools, group_pins, location
from .article_tools import READ_ARTICLE, article_context
from .contact_card_tools import ADD_FROM_CARD, CARD_TOOLS, READ_CARD, SEND_CARD, card_context
from .favorite_notes import (
    FAVORITE_NOTE_TOOLS,
    SAVE_FAVORITE_NOTE,
    SEARCH_FAVORITE_NOTES,
    favorite_context,
    supports_note_search,
)
from .friend_requests import FRIEND_TOOLS
from .group_note_tools import GROUP_NOTE_TOOLS, group_note_context
from .moments import MOMENT_TOOLS, available_moment_tools
from .music_tools import SEND_MUSIC, music_context
from .profile_tools import GET_PROFILE, UPDATE_PROFILE, available_profile_tools
from .tool_support import context as tool_context
from .tool_support import hide_tools, is_native_event, is_tool_error
from .wechat_actions import GROUP_SETTINGS, SEND_PAT

HISTORY_READ_TOOLS = {"wechat_search_messages", "wechat_get_recent_messages"}
GROUP_READ_TOOLS = {"wechat_list_group_members", "wechat_get_group_info"}
MENTION_TOOL = "wechat_mention_member"
FIND_STICKERS_TOOL = "wechat_find_stickers"
SEND_STICKER_TOOL = "wechat_send_sticker"
RECALL_TOOL = "wechat_recall_own_message"
RENAME_GROUP_TOOL = "wechat_rename_group"
SET_MY_GROUP_NICKNAME_TOOL = "wechat_set_my_group_nickname"
GROUP_SETTINGS_TOOLS = {f"wechat_{action}" for action in GROUP_SETTINGS}
GROUP_SEARCH_TOOL = "wechat_search_groups"
GROUP_MANAGEMENT_TOOLS = GROUP_SETTINGS_TOOLS | {GROUP_SEARCH_TOOL}
PROFILE_TOOLS = {GET_PROFILE, UPDATE_PROFILE}
# Contact card and music tools also run direct sends, so their own hooks filter them.
DIRECT_SEND_TOOLS = CARD_TOOLS | {SEND_MUSIC}

ALL_WECHAT_TOOLS = (
    HISTORY_READ_TOOLS
    | GROUP_READ_TOOLS
    | {
        group_pins.LIST,
        group_pins.SET,
        location.SEND_LOCATION,
        location.LIST_SAVED,
        location.SEND_SAVED,
        MENTION_TOOL,
        FIND_STICKERS_TOOL,
        SEND_STICKER_TOOL,
        RECALL_TOOL,
        RENAME_GROUP_TOOL,
        SET_MY_GROUP_NICKNAME_TOOL,
        READ_ARTICLE,
        SEND_PAT,
    }
    | GROUP_MANAGEMENT_TOOLS
    | PROFILE_TOOLS
    | attachment_tools.TOOLS
    | FAVORITE_NOTE_TOOLS
    | MOMENT_TOOLS
    | FRIEND_TOOLS
    | GROUP_NOTE_TOOLS
    | DIRECT_SEND_TOOLS
)


def is_plugin_tool(tool, owner_module):
    """Whether this tool object was registered by this plugin, not a same-name foreign tool."""
    if getattr(tool, "name", None) not in ALL_WECHAT_TOOLS:
        return False
    module_path = getattr(tool, "handler_module_path", None)
    if module_path is not None:
        return module_path == owner_module
    handler = getattr(tool, "handler", None)
    while isinstance(handler, functools.partial):
        handler = handler.func
    return callable(handler) and getattr(handler, "__module__", None) == owner_module


def has_plugin_tool(req, name, owner_module):
    return req.func_tool is not None and any(
        tool.name == name and is_plugin_tool(tool, owner_module) for tool in req.func_tool.tools
    )


class _Checks:
    """Context checks shared by the tools of one request; never kept across requests."""

    def __init__(self, event):
        self.event = event
        self._values = {}

    def memo(self, key, check):
        if key not in self._values:
            try:
                self._values[key] = check()
            except Exception as error:
                if not is_tool_error(error):
                    raise
                self._values[key] = error
        return self._values[key]

    def ctx(self, **options):
        value = self.memo(
            ("ctx", tuple(sorted(options.items()))),
            lambda: tool_context(self.event, **options),
        )
        return None if is_tool_error(value) else value

    def moment_tools(self):
        value = self.memo("moments", lambda: available_moment_tools(self.event))
        return set() if is_tool_error(value) else value

    def direct_send_ok(self, key, check):
        """Direct-send tools stay visible on an unsupported Native version to return the hint."""
        value = self.memo(key, check)
        return not is_tool_error(value) or value.status == "unsupported_version"


def _visible(name, checks):
    event = checks.event
    if name in attachment_tools.TOOLS:
        ctx = checks.ctx(send=True)
        return ctx is not None and attachment_tools.allowed(ctx, name)
    if name in HISTORY_READ_TOOLS:
        return checks.ctx() is not None
    if name in GROUP_READ_TOOLS:
        return checks.ctx(group=True) is not None
    if name in {group_pins.LIST, group_pins.SET}:
        return not is_tool_error(
            checks.memo(name, lambda: group_pins.pin_context(event, name == group_pins.SET))
        )
    if name in {location.SEND_LOCATION, location.LIST_SAVED, location.SEND_SAVED}:
        return not is_tool_error(checks.memo("location", lambda: location.tool_context(event)))
    if name == MENTION_TOOL:
        return checks.ctx(group=True, send=True) is not None
    if name == FIND_STICKERS_TOOL:
        return checks.ctx(stickers=True) is not None
    if name == SEND_STICKER_TOOL:
        return checks.ctx(stickers=True, sticker_recovery=True) is not None
    if name == RECALL_TOOL:
        ctx = checks.ctx(write=True)
        return ctx is not None and ctx.sender in ctx.adapter.native_config.wechat_action_admins
    if name == RENAME_GROUP_TOOL or name in GROUP_SETTINGS_TOOLS:
        ctx = checks.ctx(write=True, group=True)
        return ctx is not None and ctx.sender in ctx.adapter.native_config.wechat_action_admins
    if name == SET_MY_GROUP_NICKNAME_TOOL:
        return checks.ctx(write=True, group=True) is not None
    if name == GROUP_SEARCH_TOOL:
        return checks.ctx(account_admin=True) is not None
    if name in PROFILE_TOOLS:
        profile = checks.memo("profile", lambda: available_profile_tools(event))
        return not is_tool_error(profile) and name in profile
    if name in FAVORITE_NOTE_TOOLS:
        ctx = checks.memo("favorite", lambda: favorite_context(event))
        if is_tool_error(ctx):
            return False
        if name == SAVE_FAVORITE_NOTE:
            admin = ctx.adapter.admin_client
            return admin is not None and admin.account_id == ctx.account
        if name == SEARCH_FAVORITE_NOTES:
            return supports_note_search(ctx.adapter.client)
        return True
    if name in MOMENT_TOOLS:
        return name in checks.moment_tools()
    if name == READ_ARTICLE:
        return not is_tool_error(checks.memo("article", lambda: article_context(event)))
    if name in FRIEND_TOOLS:
        return checks.ctx(friends=True) is not None
    if name == SEND_PAT:
        return checks.ctx(send=True) is not None
    if name in GROUP_NOTE_TOOLS:
        return not is_tool_error(checks.memo("group_note", lambda: group_note_context(event)))
    if name in {READ_CARD, SEND_CARD}:
        return checks.direct_send_ok("card", lambda: card_context(event, add=False))
    if name == ADD_FROM_CARD:
        return checks.direct_send_ok("card_add", lambda: card_context(event, add=True))
    if name == SEND_MUSIC:
        return checks.direct_send_ok("music", lambda: music_context(event))
    return False


def filter_request_tools(event, req, *, owner_module, scope=None):
    """Remove this plugin's tools that do not apply to the event from this request only."""
    if not req.func_tool or not req.func_tool.tools:
        req.func_tool = None
        return
    targets = ALL_WECHAT_TOOLS if scope is None else ALL_WECHAT_TOOLS & set(scope)
    owned = [
        tool
        for tool in req.func_tool.tools
        if tool.name in targets and is_plugin_tool(tool, owner_module)
    ]
    if not owned:
        return
    native = is_native_event(event)
    checks = _Checks(event)
    hidden = []
    for tool in owned:
        if getattr(tool, "active", True) is False:
            hidden.append(tool)
        elif native:
            if not _visible(tool.name, checks):
                hidden.append(tool)
        # Only an authorized scheduled job can use tools outside a WeChat event.
        elif tool.name not in MOMENT_TOOLS or tool.name not in checks.moment_tools():
            hidden.append(tool)
    if hidden:
        hide_tools(req, hidden)
