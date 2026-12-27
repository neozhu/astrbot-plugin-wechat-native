import json

import pytest
from aiohttp import web
from conftest import module
from test_adapter import make_adapter, message, native_event


async def tool_event(serve, tmp_path, **options):
    adapter, queue, msg, _ = await make_adapter(serve, tmp_path, **options)
    await adapter.process_native_event(native_event(msg))
    return adapter, queue.get_nowait(), msg


@pytest.mark.parametrize("field", ["threadId", "senderId"])
async def test_reinjected_clawbot_event_cannot_read_history(serve, tmp_path, field):
    msg = message(**{field: "bot@weclaw"})
    adapter, _, _, _ = await make_adapter(serve, tmp_path, msg, enable_history_tools=True)
    try:
        # A previous plugin version could have admitted the message before reload.
        adapter.state.accept("1", msg["id"], msg["threadId"], msg["serverId"], "queued")
        converted = module("event").convert_message(msg, adapter.native_config, "bot")
        event = adapter.create_event(converted)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_get_recent_messages(event))
        assert data["status"] == "permission_denied"
    finally:
        await adapter.terminate()


async def test_history_shows_system_notices_but_preserves_recall(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    notice = dict(msg, type=10000, senderId="", body="群名已修改" + "甲" * 800)

    async def handler(req):
        return web.json_response(
            {"items": [notice, dict(notice, id="m2", recall={}, body="已撤回的内容")]}
        )

    try:
        adapter.client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_get_recent_messages(event))
        first, recalled = data["items"]
        assert data["dataOnly"] and first["type"] == 10000
        assert first["text"] == notice["body"][:800] and first["truncated"]
        assert recalled["text"] == "[已撤回]"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("scan", [{}, {"scanComplete": False}])
async def test_search_preserves_nonempty_page_and_optional_scan_status(serve, tmp_path, scan):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    calls = []

    async def handler(req):
        calls.append(req.query.get("cursor"))
        return web.json_response({"items": [msg], "nextCursor": "next", **scan})

    try:
        adapter.client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_search_messages(event, "你好"))
        assert calls == [None] and data["hasMore"]
        assert ("scanComplete" in data) == bool(scan)
        assert data.get("scanComplete") is scan.get("scanComplete")
    finally:
        await adapter.terminate()


async def test_search_resumes_after_three_empty_window_retries(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    cursors = []

    async def handler(req):
        cursors.append(req.query.get("cursor"))
        if len(cursors) == 5:
            return web.json_response({"items": [msg], "scanComplete": True})
        return web.json_response(
            {"items": [], "scanComplete": False, "nextCursor": f"native-{len(cursors)}"}
        )

    try:
        adapter.client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        first = json.loads(await plugin.wechat_search_messages(event, "你好"))
        assert cursors == [None, "native-1", "native-2", "native-3"]
        assert first["scanComplete"] is False and first["hasMore"] and not first["items"]
        assert first["nextCursor"] and first["nextCursor"] != "native-4"
        last = json.loads(
            await plugin.wechat_search_messages(event, "你好", cursor=first["nextCursor"])
        )
        assert cursors[-1] == "native-4"
        assert last["scanComplete"] is True and not last["hasMore"]
        assert last["items"][0]["text"] == "你好"
    finally:
        await adapter.terminate()


async def test_group_search_is_private_admin_and_uses_native_pinyin(serve, tmp_path):
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_history_tools=True, allowed_groups=["room@chatroom"]
    )
    calls = []

    async def handler(req):
        calls.append(dict(req.query))
        assert req.path == "/v1/accounts/a/groups"
        return web.json_response(
            {
                "items": [
                    {
                        "id": "room@chatroom",
                        "roomId": "room@chatroom",
                        "name": "项目组",
                        "remark": "工作群",
                        "savedToContacts": False,
                    },
                    {"id": "other@chatroom", "roomId": "other@chatroom", "name": "另一个群"},
                ]
            }
        )

    try:
        adapter.client.api_url = (await serve(handler)) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        assert json.loads(await plugin.wechat_search_groups(event, "xmz"))["status"] == (
            "permission_denied"
        )
        assert not calls
        event.role = "admin"
        output = json.loads(await plugin.wechat_search_groups(event, " xmz "))
        assert calls == [{"limit": "12", "search": "xmz"}]
        assert output["items"] == [
            {
                "roomId": "room@chatroom",
                "name": "项目组",
                "remark": "工作群",
                "savedToContacts": False,
            }
        ]
    finally:
        await adapter.terminate()


async def test_recent_history_is_scoped_and_disabled_by_default(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        result = json.loads(await plugin.wechat_get_recent_messages(event))
        assert result["status"] == "not_available"
        assert adapter.state.cursor == "1"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("unique", [True, False])
async def test_recent_page_hides_recall_and_binds_cursor(serve, tmp_path, unique):
    adapter, event, msg = await tool_event(
        serve,
        tmp_path,
        enable_history_tools=True,
        unique_session=unique,
    )
    calls = []

    async def page(thread, *, limit, cursor="", query=""):
        calls.append((thread, limit, cursor, query))
        return {
            "items": [dict(msg, body="secret", recall={}), dict(msg, id="m2", body="a" * 900)],
            "nextCursor": "native-next",
        }

    adapter.client.messages = page
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        result = json.loads(await plugin.wechat_get_recent_messages(event))
        assert result["ok"]
        assert result["items"][0]["text"] == "[已撤回]"
        assert len(result["items"][1]["text"]) == 800
        assert "secret" not in json.dumps(result)
        await plugin.wechat_get_recent_messages(event, cursor=result["nextCursor"])
        assert calls[-1] == ("peer", 20, "native-next", "")
        bad = json.loads(await plugin.wechat_get_recent_messages(event, 10, result["nextCursor"]))
        assert bad["status"] == "invalid_cursor"
    finally:
        await adapter.terminate()


async def test_recent_uses_native_http_and_preserves_checkpoint(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    requests = []

    async def handler(req):
        requests.append((req.method, req.path, dict(req.query)))
        return web.json_response({"items": [msg], "nextCursor": None})

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_get_recent_messages(event))
        assert data["items"][0]["text"] == "你好"
        assert requests == [("GET", "/accounts/a/threads/peer/messages", {"limit": "20"})]
        assert adapter.state.cursor == "1"
        for invalid in (True, 1.5, 0, 51, "20"):
            data = json.loads(await plugin.wechat_get_recent_messages(event, invalid))
            assert data["status"] == "invalid_request"
        assert len(requests) == 1
    finally:
        await adapter.terminate()


async def test_history_reads_link_card_text_but_hides_recalled_card(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    card = dict(
        msg,
        type=49,
        appMessageType=4,
        body=None,
        link={
            "title": "音乐分享",
            "sourceName": "音乐平台",
            "url": "https://example.invalid/music",
        },
    )

    async def history(req):
        assert req.method == "GET" and req.path == "/accounts/a/threads/peer/messages"
        return web.json_response({"items": [card, dict(card, id="m2", recall={})]})

    adapter.client.api_url = await serve(history)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        result = json.loads(await plugin.wechat_get_recent_messages(event))
        assert [item["text"] for item in result["items"]] == [
            "[链接卡片] 音乐分享\n来源：音乐平台\n链接：https://example.invalid/music",
            "[已撤回]",
        ]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("thread", ["peer", "room@chatroom", "room@im.chatroom"])
async def test_history_displays_contact_cards_only_in_private_chats(serve, tmp_path, thread):
    adapter, queue, msg, _ = await make_adapter(
        serve, tmp_path, message(threadId=thread), enable_history_tools=True, group_reply_mode="all"
    )
    card = dict(
        msg,
        id="card",
        type=42,
        body="[Shared contact]\n示例公众号",
        summary={
            "kind": "contact_card",
            "cardKind": "official_account",
            "nickname": "示例公众号",
            "username": "gh_example",
            "alias": "example",
            "verified": True,
            "certInfo": "认证机构\n示例机构",
            "antispamticket": "private-token",
        },
    )
    support_card = dict(
        card,
        id="support",
        type=67,
        summary={
            "kind": "contact_card",
            "cardKind": "customer_support",
            "nickname": "示例客服",
            "organization": "示例公司",
        },
    )

    async def history(req):
        assert req.path == f"/accounts/a/threads/{thread}/messages"
        return web.json_response(
            {
                "items": [
                    card,
                    support_card,
                    dict(card, id="recalled", recall={}),
                    dict(card, id="deleted", deleted=True),
                    dict(card, id="older", summary=None, body="<msg antispamticket='private'/>"),
                ]
            }
        )

    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(history)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        expected = ["[媒体消息]", "[媒体消息]", "[已撤回]", "[已删除]", "[媒体消息]"]
        if thread == "peer":
            expected[:2] = [
                "[联系人名片] 公众号\n昵称：示例公众号\n账号标识：gh_example\n别名：example"
                "\n认证说明：认证机构 示例机构\n认证：已认证",
                "[联系人名片] 企业微信客服\n昵称：示例客服\n企业：示例公司",
            ]
        for response in (
            await plugin.wechat_get_recent_messages(event),
            await plugin.wechat_search_messages(event, "示例"),
        ):
            data = json.loads(response)
            assert data["scope"] == "current_chat"
            assert [item["text"] for item in data["items"]] == expected
    finally:
        await adapter.terminate()


async def test_foreign_and_tampered_events_cannot_read(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    calls = []

    async def page(*args, **kwargs):
        calls.append(True)
        return {"items": [dict(msg, threadId="other")], "nextCursor": None}

    adapter.client.messages = page
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        assert (
            json.loads(await plugin.wechat_get_recent_messages(object()))["status"]
            == "not_available"
        )
        assert (
            json.loads(await plugin.wechat_get_recent_messages(event))["status"] == "not_available"
        )
        assert len(calls) == 1
        event.message_obj.raw_message["threadId"] = "other"
        assert (
            json.loads(await plugin.wechat_get_recent_messages(event))["status"]
            == "permission_denied"
        )
        assert len(calls) == 1
    finally:
        await adapter.terminate()


async def test_search_encodes_chinese_and_only_queries_current_thread(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    requests = []

    async def handler(req):
        requests.append((req.path, dict(req.query)))
        return web.json_response({"items": [], "nextCursor": None})

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_search_messages(event, "  中文 Docker &  "))
        assert data["ok"] and data["count"] == 0
        assert data["coverage"] == "local_history_may_be_partial"
        assert requests == [
            ("/accounts/a/threads/peer/messages", {"limit": "20", "query": "中文 Docker &"})
        ]
        for query in (" ", "中" * 86, None):
            data = json.loads(await plugin.wechat_search_messages(event, query))
            assert data["status"] == "invalid_request"
        assert len(requests) == 1
    finally:
        await adapter.terminate()


async def test_search_paginates_large_native_forwarded_history(serve, tmp_path):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)
    requests = []
    history = {
        "title": "记录",
        "items": [{"id": str(i), "kind": "text", "text": "x" * (60 * 1024)} for i in range(4)],
        "truncated": False,
    }
    first_page = [
        dict(
            msg,
            id=f"history-{i}",
            type=49,
            appMessageType=19,
            body="[Chat History] 记录\n" + "x" * (63 * 1024),
            chatHistory=history,
        )
        for i in range(5)
    ]

    async def handler(req):
        requests.append((req.path, dict(req.query)))
        if req.query.get("cursor") == "native-next":
            return web.json_response({"items": [msg], "nextCursor": None})
        return web.json_response({"items": first_page, "nextCursor": "native-next"})

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_search_messages(event, "记录", limit=5))
        assert data["ok"]
        assert [item["messageId"] for item in data["items"]] == [msg["id"] for msg in first_page]
        assert all(item["text"].startswith("[Chat History] 记录\n") for item in data["items"])
        assert all(len(item["text"]) == 800 and item["truncated"] for item in data["items"])
        assert data["hasMore"] and data["nextCursor"] != "native-next"
        next_page = json.loads(
            await plugin.wechat_search_messages(event, "记录", limit=5, cursor=data["nextCursor"])
        )
        assert next_page["ok"] and not next_page["hasMore"]
        assert [item["messageId"] for item in next_page["items"]] == [msg["id"]]
        path = "/v1/accounts/a/threads/peer/messages"
        assert requests == [
            (path, {"limit": "5", "query": "记录"}),
            (path, {"limit": "5", "query": "记录", "cursor": "native-next"}),
        ]
        assert adapter.state.cursor == "1"
    finally:
        await adapter.terminate()


async def test_group_info_preserves_unknowns_and_rejects_private(serve, tmp_path):
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        enable_history_tools=True,
        group_reply_mode="all",
        msg=message(threadId="room@chatroom"),
    )

    async def handler(req):
        assert req.path.endswith("/groups/room@chatroom")
        return web.json_response(
            {
                "id": "room@chatroom",
                "roomId": "room@chatroom",
                "displayName": "开发群",
                "ownerId": None,
                "announcement": "x" * 900,
            }
        )

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_get_group_info(event))
        assert data["ok"]
        assert data["group"]["ownerId"] is None
        assert len(data["group"]["announcement"]) == 800
        assert data["truncated"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("query", ["  alice dev  ", "中文 &"])
async def test_member_search_uses_native_search_on_every_page(serve, tmp_path, query):
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        enable_history_tools=True,
        group_reply_mode="all",
        msg=message(threadId="room@chatroom"),
    )
    requests = []

    async def handler(req):
        requests.append((req.path, dict(req.query)))
        if req.query.get("search") != query.strip():
            return web.json_response(
                {
                    "items": [{"id": "u2", "username": "u2", "displayName": "Bob"}],
                    "nextCursor": "unfiltered-next",
                }
            )
        return web.json_response(
            {
                "items": [
                    {
                        "id": "u1",
                        "username": "u1",
                        "displayName": "备注",
                        "roomDisplayName": "群昵称",
                        "nickname": "Alice 中文",
                        "alias": "dev&id",
                        "mentionName": "群昵称",
                        "version": "v1",
                        "privateRemark": "secret",
                    },
                ],
                "nextCursor": None if req.query.get("cursor") else "members-next",
            }
        )

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_list_group_members(event, query))
        assert data["ok"] and data["count"] == 1
        assert data["items"][0]["id"] == "u1"
        assert data["items"][0]["nickname"] == "Alice 中文"
        assert data["items"][0]["alias"] == "dev&id"
        assert data["coverage"] == "saved_members_may_be_partial"
        assert data["hasMore"]
        assert "secret" not in json.dumps(data)
        assert requests == [
            ("/accounts/a/groups/room@chatroom/members", {"limit": "20", "search": query.strip()})
        ]
        bad = json.loads(
            await plugin.wechat_list_group_members(event, "other", cursor=data["nextCursor"])
        )
        assert bad["status"] == "invalid_cursor"
        assert len(requests) == 1
        second = json.loads(
            await plugin.wechat_list_group_members(event, query, cursor=data["nextCursor"])
        )
        assert second["count"] == 1 and not second["hasMore"]
        assert second["nextCursor"] is None
        assert requests[-1] == (
            "/accounts/a/groups/room@chatroom/members",
            {"limit": "20", "cursor": "members-next", "search": query.strip()},
        )
    finally:
        await adapter.terminate()


async def test_member_list_without_search_accepts_older_member_fields(serve, tmp_path):
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        enable_history_tools=True,
        group_reply_mode="all",
        msg=message(threadId="room@chatroom"),
    )
    requests = []

    async def handler(req):
        requests.append(dict(req.query))
        return web.json_response(
            {
                "items": [{"id": "u1", "username": "u1", "displayName": "Alice"}],
                "nextCursor": None,
            }
        )

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_list_group_members(event, "  "))
        assert data["ok"] and data["count"] == 1
        assert data["items"][0]["nickname"] is None
        assert data["items"][0]["alias"] is None
        assert requests == [{"limit": "20"}]
        for query in (None, "中" * 86):
            bad = json.loads(await plugin.wechat_list_group_members(event, query))
            assert bad["status"] == "invalid_request"
        assert len(requests) == 1
    finally:
        await adapter.terminate()


async def test_group_info_in_private_chat_is_rejected(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_get_group_info(event))
        assert data["status"] == "not_in_group_chat"
    finally:
        await adapter.terminate()


async def test_native_expired_cursor_is_invalid_cursor(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)

    async def handler(req):
        if req.query.get("cursor"):
            return web.json_response({"error": {"code": "invalid_cursor"}}, status=400)
        return web.json_response({"items": [], "nextCursor": "native-old"})

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        first = json.loads(await plugin.wechat_get_recent_messages(event))
        data = json.loads(
            await plugin.wechat_get_recent_messages(event, cursor=first["nextCursor"])
        )
        assert data["status"] == "invalid_cursor"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "extra, same_group, valid", [(1, True, True), (1, False, False), (101, True, False)]
)
async def test_album_page(serve, tmp_path, extra, same_group, valid):
    adapter, event, msg = await tool_event(serve, tmp_path, enable_history_tools=True)

    async def handler(req):
        if req.query.get("cursor") == "after":
            return web.json_response({"items": [msg]})
        items = [
            dict(
                msg,
                id=str(i),
                type=3,
                body=None,
                mediaGroup={"id": "a" if not i or same_group else "b", "count": 0, "type": 1},
            )
            for i in range(extra + 1)
        ]
        return web.json_response({"items": items, "nextCursor": "after"})

    adapter.client.api_url = await serve(handler)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        page = json.loads(await plugin.wechat_get_recent_messages(event, 1))
        assert page["ok"] is valid
        if valid:
            assert [row["messageId"] for row in page["items"]] == ["0", "1"]
            following = await plugin.wechat_get_recent_messages(event, 1, page["nextCursor"])
            assert json.loads(following)["items"][0]["messageId"] == msg["id"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("query", ["", "通知"])
async def test_business_history_across_native_upgrade_pages(serve, tmp_path, query):
    thread = "gh_demo"
    adapter, event, source = await tool_event(
        serve,
        tmp_path,
        msg=message(threadId=thread, senderId=thread),
        enable_history_tools=True,
    )
    adapter.client.native_version = (4, 16, 0)

    async def history(req):
        assert req.path.endswith("/threads/gh_demo/messages")
        assert req.query.get("query", "") == query
        if "cursor" in req.query:
            assert req.query["cursor"] == "older"
            old = dict(source, id="old", serverId="100", body="通知", recall={})
            return web.json_response({"items": [old], "nextCursor": None})
        return web.json_response({"items": [source], "nextCursor": "older"})

    adapter.client.api_url = await serve(history) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        read = plugin.wechat_search_messages if query else plugin.wechat_get_recent_messages
        args = {"query": query} if query else {}
        first = json.loads(await read(event, **args))
        last = json.loads(await read(event, cursor=first["nextCursor"], **args))
        assert [i["messageId"] for i in first["items"] + last["items"]] == ["m1", "old"]
        assert last["items"][0]["text"] == "[已撤回]"
        assert not last["hasMore"] and adapter.state.cursor == "1"
    finally:
        await adapter.terminate()
