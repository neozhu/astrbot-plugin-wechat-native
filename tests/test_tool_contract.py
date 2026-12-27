import inspect
import json

import pytest
from conftest import module
from test_adapter import message
from test_history_tools import tool_event

TOOLS = {
    "wechat_search_attachments": {"limit", "offset", "dir_id", "query"},
    "wechat_send_attachment": {"attachment_id", "expected_revision"},
    "wechat_save_attachment": {
        "summary",
        "dir_id",
        "title",
        "version_note",
        "aliases",
        "when_to_send",
    },
    "wechat_update_attachment": {
        "summary",
        "title",
        "dir_id",
        "version_note",
        "attachment_id",
        "replace_file",
        "aliases",
        "when_to_send",
    },
    "wechat_delete_attachment": {"attachment_id"},
    "wechat_search_messages": {"query", "limit", "cursor"},
    "wechat_get_recent_messages": {"limit", "cursor"},
    "wechat_read_article": {"message_id", "item"},
    "wechat_get_group_info": set(),
    "wechat_list_group_members": {"query", "limit", "cursor"},
    "wechat_search_groups": {"search", "cursor"},
    "wechat_set_my_group_nickname": {"nickname"},
    "wechat_rename_group": {"name"},
    "wechat_set_group_remark": {"remark"},
    "wechat_save_group_to_contacts": {"saved"},
    "wechat_publish_group_announcement": {"text"},
    "wechat_clear_group_announcement": set(),
    "wechat_recall_own_message": {"message_id"},
    "wechat_mention_member": {"username", "text"},
    "wechat_send_pat": {"target"},
    "wechat_start_group_note": {"title", "entry_format", "extra"},
    "wechat_group_note_stats": {"title"},
    "wechat_find_stickers": {"query", "limit"},
    "wechat_send_sticker": {"selection_id"},
    "wechat_search_contact": {"query", "group_id"},
    "wechat_list_contacts": {"search", "relation", "cursor", "category"},
    "wechat_update_contact_labels": {"username", "action", "label_ids"},
    "wechat_set_contact_remark": {"username", "remark"},
    "wechat_set_contact_starred": {"username", "starred"},
    "wechat_get_friend_request": {"request_id"},
    "wechat_get_contact_details": {"username", "include_profile", "refresh"},
    "wechat_list_contact_labels": {"refresh"},
    "wechat_manage_contact_label": {"action", "name", "label_id"},
    "wechat_set_contact_labels": {"username", "label_ids", "retry_unconfirmed"},
    "wechat_send_friend_request": {"recipient_ref", "message"},
    "wechat_list_friend_requests": {"search", "direction"},
    "wechat_accept_friend_request": {"request_id"},
    "wechat_read_contact_card": {"message_id"},
    "wechat_send_contact_card": {"contact_id"},
    "wechat_add_friend_from_card": {"message_id", "message"},
    "wechat_list_group_pins": set(),
    "wechat_set_group_pin": {"pinned", "pin_id"},
    "wechat_send_location": {"name", "latitude", "longitude", "address", "coordinate_system"},
    "wechat_list_saved_locations": set(),
    "wechat_send_saved_location": {"location_id"},
    "wechat_send_music_card": {"url", "title", "singer"},
    "wechat_save_favorite_note": {"text", "include_quote"},
    "wechat_get_own_profile": {"include_avatar", "include_cover", "refresh"},
    "wechat_update_own_profile": {"nickname", "signature", "pat_suffix"},
    "wechat_get_favorite_note": {"favorite_id"},
    "wechat_search_favorite_notes": {"query", "starred", "limit", "cursor"},
    "wechat_publish_moment": {"text", "include_quote"},
    "wechat_delete_moment": {"moment_id"},
}


def test_real_astrbot_registry_exposes_scoped_tools():
    plugin = module("main").WeChatNativePlugin
    from astrbot.core.provider.register import llm_tools

    registered = {t.name: t for t in llm_tools.func_list if t.name.startswith("wechat_")}
    assert set(registered) == set(TOOLS)
    search = registered["wechat_search_attachments"].description
    notes = registered["wechat_search_favorite_notes"].parameters
    assert notes["properties"]["starred"]["type"] == "boolean"
    note_params = inspect.signature(plugin.wechat_search_favorite_notes).parameters
    assert note_params["query"].default is inspect.Parameter.empty
    assert note_params["starred"].default is None
    send = registered["wechat_send_attachment"].description
    assert "静默检索" in search and "有歧义" in search
    assert "不预告" in send and "无需文字" in send and "失败" in send
    for name, params in TOOLS.items():
        assert set(registered[name].parameters["properties"]) == params
        signature = inspect.signature(getattr(plugin, name))
        assert set(signature.parameters) - {"self", "event"} == params
        if "limit" in params:
            assert signature.parameters["limit"].default == (
                12
                if name == "wechat_find_stickers"
                else 0
                if name == "wechat_search_attachments"
                else 20
            )
        if "cursor" in params:
            assert signature.parameters["cursor"].default == ""
        assert signature.return_annotation is str
    coordinates = registered["wechat_send_location"].parameters["properties"]
    assert coordinates["latitude"]["type"] == coordinates["longitude"]["type"] == "number"
    assert (
        registered["wechat_set_group_pin"].parameters["properties"]["pinned"]["type"] == "boolean"
    )
    label_ids = registered["wechat_set_contact_labels"].parameters["properties"]["label_ids"]
    assert label_ids["type"] == "array" and label_ids["items"] == {"type": "number"}
    publish_schema = registered["wechat_publish_moment"].parameters
    assert publish_schema["properties"]["include_quote"]["type"] == "boolean"
    publish_params = inspect.signature(plugin.wechat_publish_moment).parameters
    assert publish_params["include_quote"].default is False
    assert llm_tools.get_func("loop_breaker") is None
    assert llm_tools.get_func("wechat_exit_chat") is None
    assert llm_tools.get_func("publish_moment") is None


@pytest.mark.parametrize(
    "name,params",
    [
        ("wechat_list_group_pins", {}),
        ("wechat_set_group_pin", {"pinned": True}),
        ("wechat_send_location", {"name": "park", "latitude": 0, "longitude": 0}),
        ("wechat_list_saved_locations", {}),
        ("wechat_send_saved_location", {"location_id": "place"}),
        ("wechat_get_recent_messages", {}),
        ("wechat_read_article", {}),
        ("wechat_search_messages", {"query": "Docker"}),
        ("wechat_get_group_info", {}),
        ("wechat_list_group_members", {}),
        ("wechat_set_my_group_nickname", {"nickname": "new"}),
        ("wechat_rename_group", {"name": "new"}),
        ("wechat_set_group_remark", {"remark": "new"}),
        ("wechat_save_group_to_contacts", {"saved": True}),
        ("wechat_publish_group_announcement", {"text": "new"}),
        ("wechat_clear_group_announcement", {}),
        ("wechat_list_contact_labels", {}),
        ("wechat_update_contact_labels", {"username": "u", "action": "add", "label_ids": [7]}),
        ("wechat_set_contact_remark", {"username": "u", "remark": "example"}),
        ("wechat_set_contact_starred", {"username": "u", "starred": True}),
        ("wechat_get_friend_request", {"request_id": "r"}),
        ("wechat_get_contact_details", {"username": "wxid_person"}),
        ("wechat_manage_contact_label", {"action": "create", "name": "new"}),
        ("wechat_set_contact_labels", {"username": "wxid_person", "label_ids": [7]}),
        ("wechat_recall_own_message", {}),
        ("wechat_find_stickers", {}),
        ("wechat_send_sticker", {"selection_id": "untrusted"}),
    ],
)
async def test_disabled_and_foreign_tools_make_no_http(serve, tmp_path, name, params):
    adapter, event, _ = await tool_event(serve, tmp_path)

    async def forbidden(*args, **kwargs):
        pytest.fail("disabled tool must not access Native")

    adapter.client._request = forbidden
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for source in (event, object()):
            value = await getattr(plugin, name)(source, **params)
            assert json.loads(value)["status"] == "not_available"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("unique", [True, False])
async def test_group_subsessions_cannot_expand_history_scope(serve, tmp_path, unique):
    adapter, event, msg = await tool_event(
        serve,
        tmp_path,
        enable_history_tools=True,
        unique_session=unique,
        group_reply_mode="all",
        msg=message(threadId="room@chatroom"),
    )
    calls = []

    async def messages(thread, **kwargs):
        calls.append(thread)
        return {
            "items": [dict(msg, id=str(i), body="中" * 900) for i in range(50)],
            "nextCursor": None,
        }

    adapter.client.messages = messages
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = await plugin.wechat_get_recent_messages(event, 50)
        assert len(value.encode()) <= 16384
        data = json.loads(value)
        assert data["truncated"]
        assert data["count"] == len(data["items"]) < 50
        assert calls == ["room@chatroom"]
        event.session.session_id = "a|group|other%40chatroom"
        assert (
            json.loads(await plugin.wechat_get_recent_messages(event))["status"]
            == "permission_denied"
        )
        assert calls == ["room@chatroom"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "option,value",
    [
        ("enable_history_tools", 1),
        ("enable_stickers", 1),
        ("enable_contact_cards", 1),
        ("contact_card_context_ttl_seconds", 301),
        ("enable_wechat_actions", "yes"),
        ("wechat_action_admins", "all"),
        ("moments_cron_job_ids", "all"),
        ("wechat_action_admins", [None]),
        ("admin_token_file", 42),
    ],
)
def test_tool_configuration_rejects_invalid_types(option, value):
    with pytest.raises(ValueError):
        module("config").NativeConfig.from_dict(
            {
                "server_url": "http://localhost:6174",
                "account_id": "a",
                "token": "fake",
                option: value,
            }
        )
