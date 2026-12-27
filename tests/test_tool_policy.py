"""Request-level visibility of this plugin's LLM tools (docs/SPEC-wechat-tool-visibility.md)."""

import ast
import importlib
import inspect
import json
from dataclasses import replace

import pytest
from conftest import module
from test_adapter import message
from test_history_tools import tool_event

MENTIONED = {"state": "known", "self": True, "all": False, "userIds": []}
GROUP = "room@chatroom"
ALL_OPTIONS = {
    "enable_history_tools": True,
    "enable_wechat_actions": True,
    "enable_stickers": True,
    "wechat_action_admins": ["user"],
}

PRIVATE_DEFAULT = {"wechat_send_pat", "wechat_read_contact_card", "wechat_send_contact_card"}
PRIVATE_ALL = PRIVATE_DEFAULT | {
    "wechat_search_messages",
    "wechat_get_recent_messages",
    "wechat_read_article",
    "wechat_find_stickers",
    "wechat_send_sticker",
    "wechat_recall_own_message",
}
GROUP_ALL = PRIVATE_ALL | {
    "wechat_list_group_members",
    "wechat_get_group_info",
    "wechat_mention_member",
    "wechat_rename_group",
    "wechat_set_group_remark",
    "wechat_save_group_to_contacts",
    "wechat_publish_group_announcement",
    "wechat_clear_group_announcement",
    "wechat_set_my_group_nickname",
}


def policy():
    return module("tool_policy")


def registered(owner=True):
    from astrbot.core.provider.register import llm_tools

    module("main")
    tools = [t for t in llm_tools.func_list if t.name.startswith("wechat_")]
    if owner:
        return tools
    return [replace(t, handler_module_path="other.plugin") for t in tools]


def request(tools):
    from astrbot.api.provider import ProviderRequest
    from astrbot.core.agent.tool import ToolSet

    return ProviderRequest(func_tool=ToolSet(list(tools)))


def names(req):
    return [tool.name for tool in req.func_tool.tools] if req.func_tool else []


def apply(event, tools=None, scope=None):
    req = request(registered() if tools is None else tools)
    policy().filter_request_tools(event, req, owner_module=module("main").__name__, scope=scope)
    return req


async def visible(serve, tmp_path, *, admin=False, **options):
    adapter, event, _ = await tool_event(serve, tmp_path, **options)
    if admin:
        event.role = "admin"
    try:
        return set(names(apply(event)))
    finally:
        await adapter.terminate()


def group_options(**options):
    return {
        "msg": message(threadId=GROUP, mentions=options.pop("mentions", MENTIONED)),
        "group_reply_mode": options.pop("mode", "mention"),
        **options,
    }


def test_every_registered_tool_is_classified():
    registered_names = {tool.name for tool in registered()}
    assert len(registered_names) == 53
    assert registered_names == policy().ALL_WECHAT_TOOLS


async def test_unified_hook_leaves_direct_send_tools_to_their_own_hooks():
    main = module("main")
    assert policy().DIRECT_SEND_TOOLS == policy().CARD_TOOLS | {"wechat_send_music_card"}
    plugin = object.__new__(main.WeChatNativePlugin)
    req = request(registered())
    await plugin.scope_wechat_tools(object(), req)
    # A non-WeChat event hides every tool except the ones the direct-send hooks own.
    assert set(names(req)) == policy().DIRECT_SEND_TOOLS


def test_non_wechat_event_hides_everything_without_warnings(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        module("tool_support").logger, "warning", lambda *args, **kwargs: warnings.append(args)
    )
    for event in (object(), None):
        req = apply(event)
        assert req.func_tool is None
    assert warnings == []


def test_foreign_and_disabled_tools_keep_identity_and_order():
    owned = registered()
    foreign = registered(owner=False)
    inactive = replace(owned[0], active=False)
    mixed = [foreign[0], owned[1], inactive, foreign[2], owned[3]]
    req = apply(object(), mixed)
    assert req.func_tool.tools == [foreign[0], foreign[2]]
    assert req.func_tool.tools[0] is foreign[0]


async def test_owned_inactive_tool_is_removed_not_reactivated(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path)
    try:
        pat = next(t for t in registered() if t.name == "wechat_send_pat")
        read = next(t for t in registered() if t.name == "wechat_read_contact_card")
        off = replace(pat, active=False)
        assert names(apply(event, [off, read])) == ["wechat_read_contact_card"]
        assert off.active is False
    finally:
        await adapter.terminate()


async def test_filtering_is_scoped_to_the_request_and_idempotent(serve, tmp_path):
    from astrbot.core.agent.tool import ToolSet

    adapter, event, _ = await tool_event(serve, tmp_path)
    try:
        shared = ToolSet(registered())
        hidden = request(shared.tools)
        hidden.func_tool = ToolSet(list(shared.tools))
        policy().filter_request_tools(object(), hidden, owner_module=module("main").__name__)
        assert hidden.func_tool is None
        assert len(shared.tools) == 53

        first = apply(event, shared.tools)
        second = apply(event, first.func_tool.tools)
        assert names(first) == names(second)
        assert set(names(first)) == PRIVATE_DEFAULT
        event.message_str = "完全不同的措辞"
        assert set(names(apply(event, shared.tools))) == PRIVATE_DEFAULT
    finally:
        await adapter.terminate()


async def test_private_default_configuration(serve, tmp_path):
    assert await visible(serve, tmp_path) == PRIVATE_DEFAULT


async def test_private_member_with_features_enabled(serve, tmp_path):
    assert await visible(serve, tmp_path, **ALL_OPTIONS) == PRIVATE_ALL


@pytest.mark.parametrize(
    "disabled,removed",
    [
        ("enable_history_tools", {"wechat_search_messages", "wechat_get_recent_messages"}),
        ("enable_wechat_actions", {"wechat_recall_own_message"}),
        ("enable_stickers", {"wechat_find_stickers", "wechat_send_sticker"}),
        ("enable_contact_cards", PRIVATE_DEFAULT - {"wechat_send_pat"}),
    ],
)
async def test_each_feature_switch_only_removes_its_tools(serve, tmp_path, disabled, removed):
    options = ALL_OPTIONS | {"enable_contact_cards": True, disabled: False}
    shown = await visible(serve, tmp_path, **options)
    expected = PRIVATE_ALL - removed
    if disabled == "enable_history_tools":
        expected -= {"wechat_read_article"}
    assert shown == expected


async def test_wechat_action_admins_are_separate_from_astrbot_admins(serve, tmp_path):
    friends = module("friend_requests").FRIEND_TOOLS
    options = ALL_OPTIONS | {"enable_friend_requests": True}
    # AstrBot admin who is not a WeChat action admin: no recall, but account tools.
    admin_only = await visible(
        serve, tmp_path, admin=True, **(options | {"wechat_action_admins": []})
    )
    assert "wechat_recall_own_message" not in admin_only
    assert friends <= admin_only
    assert {"wechat_search_groups", "wechat_publish_moment", "wechat_delete_moment"} <= admin_only
    # Without a token, the write-only tools that need the admin client stay hidden.
    assert not {"wechat_save_favorite_note", "wechat_add_friend_from_card"} & admin_only
    assert "wechat_get_favorite_note" in admin_only
    # WeChat action admin who is not an AstrBot admin: recall, but no account tools.
    member = await visible(serve, tmp_path, **options)
    assert "wechat_recall_own_message" in member
    assert not friends & member
    assert not {"wechat_search_groups", "wechat_publish_moment"} & member


@pytest.mark.parametrize(
    "mode,mentions,expected",
    [
        ("mention", MENTIONED, GROUP_ALL | {"wechat_start_group_note", "wechat_group_note_stats"}),
        ("all", {"state": "known", "self": False}, GROUP_ALL),
        ("all", MENTIONED, GROUP_ALL | {"wechat_start_group_note", "wechat_group_note_stats"}),
    ],
)
async def test_group_reply_modes_never_widen_visibility(
    serve, tmp_path, mode, mentions, expected
):
    options = group_options(mode=mode, mentions=mentions, **ALL_OPTIONS)
    assert await visible(serve, tmp_path, **options) == expected


@pytest.mark.parametrize(
    "mode,mentions",
    [("mention", {"state": "known", "self": False}), ("disabled", MENTIONED)],
)
async def test_unadmitted_group_messages_never_reach_a_request(serve, tmp_path, mode, mentions):
    from test_adapter import make_adapter, native_event

    options = group_options(mode=mode, mentions=mentions, **ALL_OPTIONS)
    adapter, queue, msg, _ = await make_adapter(serve, tmp_path, **options)
    try:
        await adapter.process_native_event(native_event(msg))
        assert queue.empty()
    finally:
        await adapter.terminate()


async def test_group_whitelist_hides_other_groups(serve, tmp_path):
    from test_adapter import make_adapter, native_event

    options = group_options(allowed_groups=["other@chatroom"], **ALL_OPTIONS)
    adapter, queue, msg, _ = await make_adapter(serve, tmp_path, **options)
    try:
        await adapter.process_native_event(native_event(msg))
        assert queue.empty()
    finally:
        await adapter.terminate()


async def test_group_only_tools_are_hidden_in_private_chat(serve, tmp_path):
    shown = await visible(serve, tmp_path, **ALL_OPTIONS)
    assert not shown & (policy().GROUP_READ_TOOLS | policy().GROUP_MANAGEMENT_TOOLS)
    assert not shown & {"wechat_mention_member", "wechat_set_my_group_nickname"}


async def test_group_member_without_action_admin_keeps_nickname_exception(serve, tmp_path):
    options = group_options(**(ALL_OPTIONS | {"wechat_action_admins": []}))
    shown = await visible(serve, tmp_path, **options)
    assert "wechat_set_my_group_nickname" in shown
    assert not shown & {
        "wechat_recall_own_message",
        "wechat_rename_group",
        "wechat_set_group_remark",
    }
    # Closing history does not hide mentions or stickers.
    no_history = await visible(
        serve, tmp_path, **group_options(**(ALL_OPTIONS | {"enable_history_tools": False}))
    )
    assert {"wechat_mention_member", "wechat_find_stickers"} <= no_history
    assert not no_history & {"wechat_search_messages", "wechat_list_group_members"}


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("disabled", set()),
        ("read", {"wechat_get_own_profile"}),
        # Editing also needs the admin token, which this fixture does not configure.
        ("edit", {"wechat_get_own_profile"}),
    ],
)
async def test_profile_tools_follow_management_mode(serve, tmp_path, mode, expected):
    shown = await visible(serve, tmp_path, admin=True, profile_management_mode=mode)
    assert shown & policy().PROFILE_TOOLS == expected


async def test_visibility_checks_use_the_trusted_context_flags(serve, tmp_path, monkeypatch):
    policy_module = policy()
    calls = []

    def deny(event, **options):
        calls.append(options)
        raise module("tool_support").ToolError("permission_denied")

    monkeypatch.setattr(policy_module, "tool_context", deny)
    adapter, event, _ = await tool_event(serve, tmp_path, **ALL_OPTIONS)
    try:
        scope = {"wechat_find_stickers", "wechat_send_sticker"} | policy_module.HISTORY_READ_TOOLS
        req = apply(event, scope=scope)
        assert not set(names(req)) & scope
        # One lookup per distinct option set, with recovery only for sending.
        assert sorted(map(sorted, (c.items() for c in calls))) == sorted(
            [
                [],
                [("stickers", True)],
                [("sticker_recovery", True), ("stickers", True)],
            ]
        )
    finally:
        await adapter.terminate()


async def test_revoked_permissions_block_previously_visible_tools(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, **ALL_OPTIONS)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event.role = "admin"
        shown = set(names(apply(event)))
        assert {"wechat_publish_moment", "wechat_recall_own_message"} <= shown

        # The retained plugin must still return safe refusals after a reload.
        importlib.reload(module("tool_support"))
        event.role = "member"
        post = await plugin.wechat_publish_moment(event, "test")
        assert json.loads(post)["status"] == "permission_denied"
        scheduled = await plugin.wechat_publish_moment(object(), "test")
        assert json.loads(scheduled)["status"] == "permission_denied"
        adapter.native_config = replace(adapter.native_config, enable_wechat_actions=False)
        recall = await plugin.wechat_recall_own_message(event, "target")
        assert json.loads(recall)["status"] == "not_available"
        assert adapter.state.action_intent("a", "peer", msg["id"]) is None
    finally:
        await adapter.terminate()


async def test_filtered_out_tools_still_refuse_direct_calls(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        assert json.loads(await plugin.wechat_rename_group(event, "x"))["status"] == (
            "not_available"
        )
        assert json.loads(await plugin.wechat_recall_own_message(event))["status"] == (
            "not_available"
        )
    finally:
        await adapter.terminate()


def test_command_and_tool_permission_registration_contract():
    from astrbot.core.star.filter.command import CommandFilter
    from astrbot.core.star.filter.permission import PermissionType, PermissionTypeFilter
    from astrbot.core.star.star_handler import EventType, star_handlers_registry

    main = module("main").__name__
    # The SDK silently discards this keyword, so the registry cannot detect it.
    tree = ast.parse(inspect.getsource(module("main")))
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "attr", None) == "llm_tool":
            assert all(kw.arg != "permission_type" for kw in call.keywords), call.lineno
    handlers = [h for h in star_handlers_registry if h.handler_module_path == main]

    def is_admin(handler):
        return any(
            isinstance(f, PermissionTypeFilter) and f.permission_type == PermissionType.ADMIN
            for f in handler.event_filters
        )

    commands = [
        h
        for h in handlers
        if h.event_type == EventType.AdapterMessageEvent
        and any(isinstance(f, CommandFilter) for f in h.event_filters)
    ]
    assert len(commands) == 15
    admin_commands = {h.handler_name for h in commands if is_admin(h)}
    assert admin_commands == {
        "sticker_library",
        "group_invite_qr",
        "bind_alert",
        "unbind_alert",
        "alert_status",
        "test_alert",
        "friend_subscribe",
        "friend_unsubscribe",
        "friend_status",
    }
    # AstrBot has no LLM tool permission registration: tools carry no permission filter
    # and never register as message handlers.
    tools = [h for h in handlers if h.event_type == EventType.OnCallingFuncToolEvent]
    assert len(tools) == 53
    assert not any(is_admin(h) or h.event_filters for h in tools)
    assert not [
        h
        for h in handlers
        if h.event_type == EventType.AdapterMessageEvent and h.handler_name.startswith("wechat_")
    ]
    hooks = {h.handler_name for h in handlers if h.event_type == EventType.OnLLMRequestEvent}
    assert hooks == {
        "scope_wechat_tools",
        "scope_contact_card_tools",
        "scope_music_cards",
        "attach_pdf_text",
    }


async def test_cron_events_allow_only_authorized_publish_moment_without_warnings(
    serve, tmp_path, monkeypatch
):
    from test_adapter import make_adapter
    from test_moments import cron_event

    warnings = []
    monkeypatch.setattr(
        module("tool_support").logger, "warning", lambda *args, **kwargs: warnings.append(args)
    )
    adapter, _, _, _ = await make_adapter(serve, tmp_path, moments_cron_job_ids=["allowed-job"])
    adapter.state.bind_server("server-1")
    try:
        foreign = replace(registered()[0], handler_module_path="other.plugin")
        valid = cron_event(adapter, job="allowed-job")
        req = apply(valid, [foreign, *registered()])
        assert names(req) == [foreign.name, "wechat_publish_moment"]
        assert req.func_tool.tools[0] is foreign

        for forged in (
            cron_event(adapter, job="other-job"),
            cron_event(adapter, role="member"),
            cron_event(adapter, source="plugin"),
        ):
            assert names(apply(forged, [foreign, *registered()])) == [foreign.name]
        assert warnings == []
    finally:
        await adapter.terminate()


async def test_music_and_card_hooks_preserve_unsupported_version_and_quietly_hide_foreign_events(
    serve, tmp_path, monkeypatch
):
    warnings = []
    monkeypatch.setattr(
        module("tool_support").logger, "warning", lambda *args, **kwargs: warnings.append(args)
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    req_non_wechat = request(registered())
    await plugin.scope_wechat_tools(object(), req_non_wechat)
    await plugin.scope_contact_card_tools(object(), req_non_wechat)
    await plugin.scope_music_cards(object(), req_non_wechat)
    assert req_non_wechat.func_tool is None
    assert warnings == []

    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_contact_cards=True, enable_music_cards=True
    )
    try:
        adapter.contact_cards.unsupported = True
        adapter.client.native_version = (4, 1, 0)
        shown = set(names(apply(event)))
        assert {
            "wechat_send_contact_card",
            "wechat_read_contact_card",
            "wechat_send_music_card",
        } <= shown
        assert "wechat_add_friend_from_card" not in shown
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("kind", ["contact_card", "music"])
async def test_direct_send_ignores_foreign_tool_with_same_name(serve, tmp_path, kind):
    from test_adapter import make_adapter, native_event
    from test_music_cards import SONG_URL

    plugin = object.__new__(module("main").WeChatNativePlugin)
    if kind == "music":
        name, hook = "wechat_send_music_card", plugin.scope_music_cards
        body = f"把《晴天》发成音乐卡片 {SONG_URL}"
    else:
        name, hook = "wechat_send_contact_card", plugin.scope_contact_card_tools
        body = "把你的微信名片发给我"
    adapter, queue, msg, posts = await make_adapter(
        serve, tmp_path, message(body=body), enable_music_cards=True
    )
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        owned = next(t for t in registered() if t.name == name)
        foreign = replace(owned, handler_module_path="other.plugin")
        req = request([foreign, replace(owned, active=False)])
        await hook(event, req)
        assert req.func_tool.tools == [foreign]
        assert req.func_tool.tools[0] is foreign
        assert not posts and not event.is_stopped()

        req = request([foreign, owned])
        await hook(event, req)
        assert req.func_tool.tools[0] is foreign
        assert [payload["kind"] for _, payload in posts] == [kind]
        assert event.is_stopped()
    finally:
        await adapter.terminate()


async def test_recall_cooldown_and_sticker_recovery_visibility(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, **ALL_OPTIONS)
    try:
        # Sticker recovery: needs_review + existing send op keeps send_sticker, hides find_stickers.
        adapter.state.mark_message(msg["id"], "needs_review")
        adapter.state.claim_sticker(
            "a", "peer", msg["id"], "send", "k-sticker", "target", "{}", 1.0
        )
        recovered = set(names(apply(event)))
        assert recovered == {"wechat_send_sticker"}

        # Loop cooldown hides all tools including recovery.
        adapter.state.set_cooldown("a", "peer", 10**12)
        assert names(apply(event)) == []

        # Recalled source hides everything.
        adapter.state.set_cooldown("a", "peer", 0.0)
        adapter.state.mark_message(msg["id"], "queued")
        event.message_obj.raw_message["recall"] = {"at": "now"}
        assert names(apply(event)) == []
    finally:
        await adapter.terminate()


async def test_probability_mode_and_wecom_group_exclusion(serve, tmp_path):
    # Probability mode without wake: article tool stays hidden, no extra wake set.
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        **group_options(
            mode="probability", mentions={"state": "known", "self": False}, **ALL_OPTIONS
        ),
    )
    try:
        assert not event.is_wake
        shown = set(names(apply(event)))
        assert "wechat_read_article" not in shown
        assert not event.is_wake
    finally:
        await adapter.terminate()

    # WeCom @im.chatroom is never treated as an allowed private/group surface for excluded modules.
    adapter2, event2, _ = await tool_event(
        serve,
        tmp_path,
        msg=message(threadId="wecom@im.chatroom"),
        enable_history_tools=True,
        enable_friend_requests=True,
        enable_contact_cards=True,
        enable_music_cards=True,
        enable_wechat_actions=True,
        profile_management_mode="read",
    )
    event2.role = "admin"
    try:
        shown2 = set(names(apply(event2)))
        assert not shown2 & (policy().FRIEND_TOOLS | {"wechat_search_groups"})
        assert not shown2 & {
            "wechat_read_article",
            "wechat_send_contact_card",
            "wechat_read_contact_card",
            "wechat_send_music_card",
            "wechat_get_own_profile",
            "wechat_get_favorite_note",
            "wechat_search_favorite_notes",
            "wechat_publish_moment",
        }
        plugin = object.__new__(module("main").WeChatNativePlugin)
        contacts = await plugin.wechat_list_contacts(event2)
        assert json.loads(contacts)["status"] == "permission_denied"
        groups = await plugin.wechat_search_groups(event2, "test")
        assert json.loads(groups)["status"] == "permission_denied"
    finally:
        await adapter2.terminate()


def test_empty_tool_set_is_normalized():
    assert apply(object(), []).func_tool is None


def test_hide_tools_never_removes_by_name():
    owned = registered()[0]
    foreign = replace(owned, handler_module_path="other.plugin")
    req = request([owned, foreign])
    module("tool_support").hide_tools(req, [owned.name, owned])
    assert req.func_tool.tools == [foreign]
    assert req.func_tool.tools[0] is foreign


def test_recall_and_note_descriptions_preserve_target_and_count_semantics():
    descriptions = {t.name: t.description for t in registered()}
    assert "目标含糊先追问" in descriptions["wechat_recall_own_message"]
    assert "未注明人数的报名条数" in descriptions["wechat_group_note_stats"]


async def test_reloaded_event_class_preserves_visibility(serve, tmp_path, monkeypatch):
    adapter, event, _ = await tool_event(serve, tmp_path, **ALL_OPTIONS)
    try:
        support = module("tool_support")
        reloaded = type(
            "WeChatNativeEvent",
            (support.WeChatNativeEvent.__bases__[0],),
            {"__module__": support.WeChatNativeEvent.__module__},
        )
        monkeypatch.setattr(support, "WeChatNativeEvent", reloaded)
        assert set(names(apply(event))) == PRIVATE_ALL
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "mode,quote_sender,mentions,expected",
    [
        (
            "mention",
            "bot",
            {"state": "known", "self": False, "all": False, "userIds": []},
            GROUP_ALL | {"wechat_start_group_note", "wechat_group_note_stats"},
        ),
        (
            "mention",
            "bot",
            {"state": "known", "self": False, "all": False, "userIds": ["other"]},
            set(),
        ),
        (
            "all",
            "bot",
            {"state": "known", "self": False, "all": False, "userIds": []},
            GROUP_ALL | {"wechat_start_group_note", "wechat_group_note_stats"},
        ),
        (
            "all",
            "bot",
            {"state": "known", "self": False, "all": False, "userIds": ["other"]},
            GROUP_ALL,
        ),
        ("all", "other", {"state": "known", "self": False}, GROUP_ALL),
        (
            "probability",
            "bot",
            {"state": "known", "self": False, "all": False, "userIds": []},
            GROUP_ALL | {"wechat_start_group_note", "wechat_group_note_stats"},
        ),
        (
            "probability",
            "bot",
            {"state": "known", "self": False, "all": False, "userIds": ["other"]},
            GROUP_ALL
            - {"wechat_read_article", "wechat_search_attachments", "wechat_send_attachment"},
        ),
        (
            "probability",
            "other",
            {"state": "known", "self": False},
            GROUP_ALL
            - {"wechat_read_article", "wechat_search_attachments", "wechat_send_attachment"},
        ),
        ("disabled", "bot", {"state": "known", "self": False}, set()),
    ],
)
async def test_group_direct_quote_of_bot_tool_visibility(
    serve, tmp_path, mode, quote_sender, mentions, expected
):
    msg = message(
        threadId=GROUP,
        type=49,
        appMessageType=57,
        body="继续",
        mentions=mentions,
        quote={
            "serverId": "899",
            "senderId": quote_sender,
            "type": 1,
            "state": "embedded",
            "embeddedText": "消息",
        },
    )
    initial_mode = "all" if mode in {"disabled", "mention"} else mode
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=msg, group_reply_mode=initial_mode, **ALL_OPTIONS
    )
    try:
        if mode != initial_mode:
            adapter.native_config = replace(adapter.native_config, group_reply_mode=mode)
        shown = set(names(apply(event)))
        assert shown == expected
    finally:
        await adapter.terminate()


async def test_native_415_tools_require_capabilities_and_current_group(serve, tmp_path):
    token = tmp_path / "admin"
    token.write_text("admin")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        **group_options(**ALL_OPTIONS),
        admin_token_file=str(token),
        enable_location=True,
    )
    new = {
        "wechat_list_group_pins",
        "wechat_set_group_pin",
        "wechat_send_location",
        "wechat_list_saved_locations",
        "wechat_send_saved_location",
    }
    try:
        for version in (None, (4, 14, 0)):
            adapter.client.native_version = version
            assert not new.intersection(names(apply(event)))
        adapter.client.native_version = (4, 15, 0)
        assert new.issubset(names(apply(event)))
        adapter._events.clear()
        assert not new.intersection(names(apply(event)))
    finally:
        await adapter.terminate()
