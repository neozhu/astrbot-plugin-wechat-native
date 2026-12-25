import pytest
from aiohttp import web
from test_adapter import (
    make_adapter,
    message,
    native_event,
    no_telemetry,  # noqa: F401
)
from test_native_client import VALID_JPEG, client, media_asset, receipt


@pytest.mark.parametrize("thread", ["peer", "room@chatroom"])
async def test_reply_component_sends_native_quote_with_group_auto_mention(serve, tmp_path, thread):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain, Reply

    adapter, queue, msg, sent = await make_adapter(
        serve, tmp_path, message(threadId=thread, mentions={"state": "known", "self": True})
    )
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        await event.send(MessageChain([Reply(id="m1", message_str="不可信正文"), Plain("同意")]))
        expected = {
            "threadId": thread,
            "text": "同意",
            "quote": {"messageId": "m1", "serverId": "900"},
        }
        if thread.endswith("@chatroom"):
            expected["mentions"] = {"userIds": ["user"]}
        assert sent[0][1] == expected
        assert adapter.state.message_status("m1") == "replied"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "recipient,mentions",
    [
        ("user", {"userIds": ["user"]}),
        ("other", {"userIds": ["other"]}),
        ("all", {"all": True}),
    ],
)
async def test_quote_preserves_explicit_group_mentions(serve, tmp_path, recipient, mentions):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import At, Plain, Reply

    adapter, queue, msg, sent = await make_adapter(
        serve,
        tmp_path,
        message(threadId="room@chatroom", mentions={"state": "known", "self": True}),
    )
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        await event.send(MessageChain([Reply(id="m1"), At(qq=recipient), Plain("同意")]))
        assert sent[0][1]["mentions"] == mentions
        assert sent[0][1]["quote"] == {"messageId": "m1", "serverId": "900"}
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("case", ["multiple", "empty_id", "too_long"])
async def test_invalid_quote_chain_is_rejected_before_submission(serve, tmp_path, case):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain, Reply

    parts = {
        "multiple": [Reply(id="m1"), Reply(id="m2"), Plain("回复")],
        "empty_id": [Reply(id=""), Plain("回复")],
        "too_long": [Reply(id="m1"), Plain("中" * 5462)],
    }[case]
    adapter, queue, msg, sent = await make_adapter(
        serve,
        tmp_path,
        message(threadId="room@chatroom", mentions={"state": "known", "self": True}),
    )
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        with pytest.raises(ValueError):
            await event.send(MessageChain(parts))
        assert sent == []
        assert adapter.state.db.execute("SELECT COUNT(*) FROM sends").fetchone()[0] == 0
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "changes",
    [
        {"accountId": "foreign"},
        {"threadId": "other"},
        {"id": "wrong"},
        {"serverId": None},
        {"serverId": 900},
        {"recall": {"observedAt": "now"}},
    ],
)
async def test_quote_target_must_be_available_in_same_account_and_chat(serve, tmp_path, changes):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain, Reply

    adapter, _, _, sent = await make_adapter(serve, tmp_path)
    target = message(**changes)

    async def read(message_id):
        return target

    adapter.client.message = read
    try:
        with pytest.raises(ValueError):
            await adapter.send_chain("peer", MessageChain([Reply(id="m1"), Plain("回复")]))
        assert sent == []
        assert adapter.state.db.execute("SELECT COUNT(*) FROM sends").fetchone()[0] == 0
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mentions", [None, {"userIds": ["other"]}, {"all": True}])
async def test_native_quote_preserves_server_id_and_recovers_original_receipt(serve, mentions):
    requests = []

    async def handler(req):
        requests.append(req.method)
        if req.method == "POST":
            expected = {
                "threadId": "room@chatroom",
                "text": "回复",
                "quote": {"messageId": "opaque/id", "serverId": "18446744073709551615"},
            }
            if mentions:
                expected["mentions"] = mentions
            assert await req.json() == expected
            return web.json_response({"error": {"code": "timeout"}}, status=503)
        assert req.query["key"] == "original-quote-key"
        return web.json_response(receipt())

    async with client(await serve(handler)) as c:
        result = await c.send_text(
            "room@chatroom",
            "回复",
            "original-quote-key",
            mentions=mentions,
            quote={
                "messageId": "opaque/id",
                "serverId": "18446744073709551615",
            },
        )
    assert result["state"] == "accepted"
    assert requests == ["POST", "GET"]


async def test_source_recall_during_other_quote_read_still_prevents_reply(serve, tmp_path):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain, Reply

    adapter, queue, msg, sent = await make_adapter(serve, tmp_path)
    original = adapter.client.message

    async def read(message_id):
        if message_id == "m2":
            adapter.state.recall("peer", "900", "m1")
            return message(id="m2", serverId="901")
        return await original(message_id)

    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        adapter.client.message = read
        await event.send(MessageChain([Reply(id="m2"), Plain("回复")]))
        assert sent == []
        assert adapter.state.message_status("m1") == "recalled"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "state,expected",
    [
        ("embedded", "引用原文"),
        ("recalled", "撤回"),
        ("missing", "不可用"),
        ("unsupported", "不支持"),
        ("unknown", "不可用"),
    ],
)
async def test_incoming_quote_exposes_only_available_embedded_text(
    serve, tmp_path, state, expected
):
    from astrbot.api.message_components import Reply

    msg = message(
        type=49,
        appMessageType=57,
        body="你的看法呢？",
        quote={
            "serverId": "18446744073709551615",
            "type": 1,
            "state": state,
            "senderId": "author",
            "embeddedText": "引用原文",
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg)
    try:
        await adapter.process_native_event(native_event(msg))
        assert not queue.empty()
        event = queue.get_nowait()
        quote = next(
            component for component in event.get_messages() if isinstance(component, Reply)
        )
        assert expected in quote.message_str
        if state != "embedded":
            assert "引用原文" not in quote.message_str
        assert event.message_str == "你的看法呢？"
        assert event.message_obj.raw_message["quote"]["serverId"] == "18446744073709551615"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "state,text,expected",
    [
        ("unsupported", "机器人回复", "机器人回复"),
        ("unsupported", None, "不支持此引用消息的内容"),
        ("unsupported", "  ", "不支持此引用消息的内容"),
        pytest.param("unsupported", "文" * 16385, "文" * 16384, id="bounded"),
        ("recalled", "机器人回复", "引用消息已撤回"),
    ],
)
async def test_nested_group_quote(serve, tmp_path, state, text, expected):
    from astrbot.api.message_components import Reply

    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        mentions={"state": "known", "self": True},
        quote={
            "serverId": "12345",
            "type": 49,
            "appMessageType": 57,
            "state": state,
            "embeddedText": text,
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg)
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        reply = next(c for c in event.get_messages() if isinstance(c, Reply))
        assert reply.message_str == expected
        assert reply.chain[0].text == expected
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "thread,quote_type,state,summary_kind,expected",
    [
        (
            "peer", 42, "embedded", "contact_card",
            "[联系人名片] 个人\n昵称：小林\n账号标识：wxid_lin\n别名：lin123",
        ),
        (
            "peer", 66, "embedded", "contact_card",
            "[联系人名片] 企业微信\n昵称：小林\n账号标识：lin@openim\n企业：示例公司",
        ),
        ("peer", 66, "embedded", None, "[Shared contact]\n小林"),
        ("peer", 66, "embedded", "future_kind", "[Shared contact]\n小林"),
        ("peer", 66, "recalled", "contact_card", "引用消息已撤回"),
        ("peer", 66, "missing", "contact_card", "引用消息内容不可用"),
        ("peer", 67, "unsupported", "contact_card", "不支持此引用消息的内容"),
        ("room@chatroom", 66, "embedded", "contact_card", "[Shared contact]\n小林"),
        ("room@im.chatroom", 66, "embedded", "contact_card", "[Shared contact]\n小林"),
    ],
)
async def test_contact_card_quote_adds_details_only_in_private_chats(
    serve, tmp_path, thread, quote_type, state, summary_kind, expected
):
    from astrbot.api.message_components import Reply

    reference = {
        "type": quote_type,
        "state": state,
        "serverId": "899",
        "embeddedText": "[Shared contact]\n小林",
    }
    if summary_kind is not None:
        fields = (
            {"cardKind": "personal", "username": "wxid_lin", "alias": "lin123"}
            if quote_type == 42
            else {"cardKind": "wecom", "username": "lin@openim", "organization": "示例公司"}
        )
        reference["embeddedSummary"] = {
            "kind": summary_kind,
            "nickname": "小林",
            "antispamticket": "private-token",
            **fields,
        }
    msg = message(
        threadId=thread, type=49, appMessageType=57, body="这是谁的名片？", quote=reference
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg, group_reply_mode="all")
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        reply = next(
            component for component in event.get_messages() if isinstance(component, Reply)
        )
        assert reply.message_str == expected
        assert reply.chain[0].text == expected
        assert event.message_str == "这是谁的名片？"
    finally:
        await adapter.terminate()


async def make_forwarded_quote_adapter(
    serve, tmp_path, *, subtype=19, quoted_subtype=19, group_reply_mode="mention", large=False
):
    original = message(
        id="forwarded-msg",
        threadId="room@chatroom",
        serverId="899",
        senderId="author",
        type=49,
        appMessageType=subtype,
        body="[Chat History] 排查记录\n小林: 构建失败\n小周: [Image]\n小周: 缺少依赖",
        chatHistory={
            "title": "排查记录",
            "items": [
                {"id": "0", "kind": "text", "senderName": "小林", "text": "构建失败"},
                {"id": "1", "kind": "image", "senderName": "小周"},
                {"id": "2", "kind": "text", "senderName": "小周", "text": "缺少依赖"},
            ],
            "truncated": False,
        },
    )
    if large:
        # Beta checks the text budget before each item. The final item's fields
        # can take it past 256 KiB, and JSON escaping expands the backslashes.
        field = "\\" * (64 * 1024)
        original["chatHistory"]["items"] = [
            {"id": str(i), "kind": "text", "text": field} for i in range(3)
        ] + [
            {"id": "3", "kind": "text", "text": field[:-1024]},
            {
                "id": "4",
                "kind": "text",
                "text": field,
                "title": field,
                "senderName": field,
                "sentAtText": field,
            },
        ]
        original["chatHistory"]["truncated"] = True
        original["body"] = "[Chat History] 排查记录\n" + field[: 63 * 1024]
        assert len(web.json_response(original).body) > 1024 * 1024
    msg = message(
        id="forwarded-reply",
        threadId=original["threadId"],
        type=49,
        appMessageType=57,
        body="@bot\u2005该怎么解决？",
        mentions={"state": "known", "self": True},
        quote={
            "serverId": original["serverId"],
            "senderId": original["senderId"],
            "type": 49,
            "appMessageType": quoted_subtype,
            "state": "embedded" if subtype == 19 else "unsupported",
            "embeddedText": "排查记录" if subtype == 19 else None,
        },
    )

    async def custom_serve(default_handler):
        async def handler(req):
            if req.path.endswith("/messages/forwarded-msg"):
                return web.json_response(original)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, sent = await make_adapter(
        custom_serve, tmp_path, msg, group_reply_mode=group_reply_mode
    )
    await adapter.process_native_event(native_event(original))
    assert queue.empty()
    assert adapter.state.cursor == "1"
    return adapter, queue, msg, original, sent


@pytest.mark.parametrize("subtype,quoted_subtype", [(19, 19), (40, 40), (40, None)])
async def test_group_quote_reads_the_referenced_forwarded_chat(
    serve, tmp_path, subtype, quoted_subtype
):
    from astrbot.api.message_components import Reply

    adapter, queue, msg, original, _ = await make_forwarded_quote_adapter(
        serve, tmp_path, subtype=subtype, quoted_subtype=quoted_subtype
    )
    try:
        await adapter.process_native_event(native_event(msg, cursor="2"))
        event = queue.get_nowait()
        reply = next(part for part in event.get_messages() if isinstance(part, Reply))
        assert reply.message_str == original["body"]
        assert "小周: [Image]" in reply.chain[0].text
        assert reply.chain[0].text.endswith("小周: 缺少依赖")
        assert event.get_message_str() == "该怎么解决？"
    finally:
        await adapter.terminate()


async def test_large_forwarded_chat_advances_cursor_and_keeps_quote_bounded(serve, tmp_path):
    from astrbot.api.message_components import Reply

    adapter, queue, msg, _, _ = await make_forwarded_quote_adapter(serve, tmp_path, large=True)
    try:
        await adapter.process_native_event(native_event(msg, cursor="2"))
        event = queue.get_nowait()
        reply = next(part for part in event.get_messages() if isinstance(part, Reply))
        assert reply.message_str.startswith("[Chat History] 排查记录\n")
        assert reply.message_str.endswith("\n[聊天记录已截断]")
        assert len(reply.message_str) == 16_384
        assert adapter.state.cursor == "2"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "scenario", ["typed_mention", "other_group", "sender_changed", "unexpanded"]
)
async def test_unverified_forwarded_chat_keeps_the_embedded_quote(serve, tmp_path, scenario):
    from astrbot.api.message_components import Reply

    adapter, queue, msg, original, _ = await make_forwarded_quote_adapter(
        serve, tmp_path, group_reply_mode="all"
    )
    if scenario == "typed_mention":
        msg["mentions"] = {"state": "known", "self": False}
    elif scenario == "other_group":
        msg["threadId"] = "other@chatroom"
    elif scenario == "sender_changed":
        original["senderId"] = "other"
    else:
        original["body"] = "排查记录"
    try:
        await adapter.process_native_event(native_event(msg, cursor="2"))
        event = queue.get_nowait()
        reply = next(part for part in event.get_messages() if isinstance(part, Reply))
        assert reply.message_str == "排查记录"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("when", ["before_read", "before_send", "after_reinjection"])
async def test_recalled_forwarded_chat_cannot_be_used_to_reply(serve, tmp_path, when):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain

    adapter, queue, msg, original, sent = await make_forwarded_quote_adapter(serve, tmp_path)
    try:
        if when == "before_read":
            original["recall"] = {}
        await adapter.process_native_event(native_event(msg, cursor="2"))
        if when == "before_read":
            assert queue.empty()
        else:
            event = queue.get_nowait()
            if when == "after_reinjection":
                event = adapter.create_event(event.message_obj)
            original["recall"] = {}
            await event.send(MessageChain([Plain("请安装缺少的依赖")]))
            assert event.is_stopped()
        assert sent == []
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "kind,subtype,mentioned,expected",
    [
        (49, 57, True, True),
        (49, 57, False, False),
        (49, 5, True, False),
    ],
)
async def test_incoming_quotes_obey_group_trigger_rules(
    serve,
    tmp_path,
    kind,
    subtype,
    mentioned,
    expected,
):
    msg = message(
        threadId="room@chatroom",
        type=kind,
        appMessageType=subtype,
        mentions={"state": "known", "self": mentioned},
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg)
    try:
        await adapter.process_native_event(native_event(msg))
        assert (not queue.empty()) is expected
    finally:
        await adapter.terminate()


async def test_quote_can_target_another_saved_message(serve, tmp_path):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain, Reply

    adapter, queue, msg, sent = await make_adapter(serve, tmp_path)
    original = adapter.client.message

    async def read(message_id):
        if message_id == "m2":
            return message(id="m2", serverId="18446744073709551615")
        return await original(message_id)

    try:
        await adapter.process_native_event(native_event(msg))
        adapter.client.message = read
        await queue.get_nowait().send(MessageChain([Reply(id="m2"), Plain("回复旧消息")]))
        assert sent[0][1]["quote"] == {
            "messageId": "m2",
            "serverId": "18446744073709551615",
        }
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("use_recall_event", [True, False])
async def test_embedded_reference_recall_cancels_reply(serve, tmp_path, use_recall_event):
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain

    msg = message(
        type=49,
        appMessageType=57,
        body="解释一下",
        quote={
            "serverId": "899",
            "type": 1,
            "state": "embedded",
            "senderId": "author",
            "embeddedText": "随后撤回的敏感文本",
        },
    )
    adapter, queue, _, sent = await make_adapter(serve, tmp_path, msg)
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        if use_recall_event:
            await adapter.process_native_event(
                {
                    "cursor": "2",
                    "kind": "message.recalled",
                    "data": {"threadId": "peer", "serverId": "899", "messageId": "original"},
                }
            )
            assert event.is_stopped()
        else:
            msg["quote"] = {"serverId": "899", "type": 1, "state": "recalled"}
        await event.send(MessageChain([Plain("根据引用文本生成的旧回答")]))
        assert sent == []
        assert adapter.state.message_status("m1") == "no_reply"
    finally:
        await adapter.terminate()


async def test_private_quoted_image_resolves_via_current_message_id(serve, tmp_path):
    import asyncio

    from astrbot.api.message_components import Image, Plain, Reply

    media_paths = []
    msg = message(
        id="quote-msg-1",
        type=49,
        appMessageType=57,
        body="帮我看看这张图",
        quote={
            "serverId": "original-server-id-899",
            "type": 3,
            "state": "embedded",
            "senderId": "author",
            "embeddedImage": True,
            "embeddedText": "",
        },
    )

    async def custom_serve(default_handler):
        async def handler(req):
            if req.path.endswith("/media"):
                media_paths.append(req.path)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, _ = await make_adapter(custom_serve, tmp_path, msg)
    try:
        await adapter.process_native_event(native_event(msg))
        event = await asyncio.wait_for(queue.get(), 1)
        assert media_paths == ["/v1/accounts/a/messages/quote-msg-1/media"]
        assert event.message_str == "帮我看看这张图"
        components = event.get_messages()
        assert [type(c) for c in components] == [Reply, Plain, Image]
        assert components[0].message_str == "[图片]"
        assert "不支持" not in components[0].message_str
        assert not any(isinstance(c, Image) for c in components[0].chain)
    finally:
        await adapter.terminate()


async def make_quote_fallback_adapter(
    serve,
    tmp_path,
    *,
    thread="peer",
    status=409,
    code="media_metadata_invalid",
    original_media_error=None,
    download_hook=None,
):
    original = message(
        id="original-native-id",
        serverId="899",
        senderId="author",
        type=3,
        threadId=thread,
        body=None,
    )
    msg = message(
        id="quote-msg",
        threadId=thread,
        type=49,
        appMessageType=57,
        body="帮我分析这张图",
        mentions={"state": "known", "self": True},
        quote={
            "serverId": "899",
            "senderId": "author",
            "type": 3,
            "state": "embedded",
            "embeddedImage": True,
        },
    )
    requests = []

    async def custom_serve(default_handler):
        async def handler(req):
            requests.append(req.path)
            if req.path.endswith("/messages/quote-msg/media"):
                return web.json_response({"error": {"code": code}}, status=status)
            if req.path.endswith("/messages/original-native-id"):
                return web.json_response(original)
            if req.path.endswith("/messages/original-native-id/media"):
                if original_media_error:
                    error_status, error_code = original_media_error
                    return web.json_response({"error": {"code": error_code}}, status=error_status)
                return web.json_response(
                    {
                        "items": [
                            media_asset("asset-1", accountId="a", message_id="original-native-id")
                        ]
                    }
                )
            if req.path.endswith("/media/asset-1/content") and download_hook:
                await download_hook(original, msg)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, sent = await make_adapter(custom_serve, tmp_path, msg)
    adapter.state.accept("1", original["id"], thread, "899", "replied")
    return adapter, queue, msg, original, sent, requests


@pytest.mark.parametrize("thread", ["peer", "room@chatroom"])
async def test_quoted_image_metadata_error_uses_verified_original(serve, tmp_path, thread):
    import asyncio
    import base64

    from astrbot.api.message_components import Image, Reply

    adapter, queue, msg, _, sent, requests = await make_quote_fallback_adapter(
        serve, tmp_path, thread=thread
    )
    msg["body"] = "这是什么意思？"
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.qsize() == 1
        event = queue.get_nowait()
        assert event.message_str == "这是什么意思？"
        images = [part for part in event.get_messages() if isinstance(part, Image)]
        assert len(images) == 1
        assert images[0].file == "base64://" + base64.b64encode(VALID_JPEG).decode()
        reply = next(part for part in event.get_messages() if isinstance(part, Reply))
        assert not any(isinstance(part, Image) for part in reply.chain)
        media_paths = [path for path in requests if path.endswith("/media")]
        assert media_paths == [
            "/v1/accounts/a/messages/quote-msg/media",
            "/v1/accounts/a/messages/original-native-id/media",
        ]
        assert sent == []
        await adapter.process_native_event(native_event(msg, "3"))
        assert queue.empty()
        assert [path for path in requests if path.endswith("/media")] == media_paths
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "changes",
    [
        {"accountId": "other"},
        {"threadId": "other-peer"},
        {"id": "other-id"},
        {"serverId": "other-server"},
        {"senderId": "other-author"},
        {"type": 1},
    ],
)
async def test_quoted_image_fallback_rejects_original_identity_changes(serve, tmp_path, changes):
    import asyncio

    adapter, queue, msg, original, sent, requests = await make_quote_fallback_adapter(
        serve, tmp_path
    )
    original.update(changes)
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty()
        assert len(sent) == 1
        assert not any(path.endswith("/original-native-id/media") for path in requests)
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("known_elsewhere", [False, True])
async def test_quoted_image_fallback_requires_original_in_same_chat(
    serve, tmp_path, known_elsewhere
):
    import asyncio

    adapter, queue, msg, _, sent, requests = await make_quote_fallback_adapter(serve, tmp_path)
    msg["quote"]["serverId"] = "unknown-server"
    if known_elsewhere:
        adapter.state.accept("2", "foreign-original", "another-chat", "unknown-server", "ignored")
    try:
        await adapter.process_native_event(native_event(msg, "3"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty()
        assert len(sent) == 1
        assert not any(path.endswith("/original-native-id") for path in requests)
        assert not any("unknown-server" in path for path in requests)
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("after_dispatch", [False, True])
async def test_quoted_image_fallback_original_recall_suppresses_reply(
    serve, tmp_path, after_dispatch
):
    import asyncio

    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain

    adapter, queue, msg, original, sent, _ = await make_quote_fallback_adapter(serve, tmp_path)
    if not after_dispatch:
        original["recall"] = {"observedAt": "now"}
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        if after_dispatch:
            assert queue.qsize() == 1
            event = queue.get_nowait()
            original["recall"] = {"observedAt": "now"}
            await event.send(MessageChain([Plain("根据原图生成的回答")]))
            assert event.is_stopped()
        assert queue.empty()
        assert sent == []
        assert adapter.state.message_status(msg["id"]) == "no_reply"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "status,code",
    [
        (403, "insufficient_scope"),
        (404, "media_not_cached"),
        (500, "media_metadata_invalid"),
        (409, "media_integrity_failed"),
    ],
)
async def test_quoted_image_fallback_does_not_mask_other_native_errors(
    serve, tmp_path, status, code
):
    import asyncio

    adapter, queue, msg, _, sent, requests = await make_quote_fallback_adapter(
        serve, tmp_path, status=status, code=code
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty()
        assert len(sent) == 1
        assert not any(path.endswith("/original-native-id") for path in requests)
    finally:
        await adapter.terminate()


async def test_quoted_image_fallback_media_recall_keeps_trigger_unrecalled(serve, tmp_path):
    import asyncio

    adapter, queue, msg, _, sent, _ = await make_quote_fallback_adapter(
        serve, tmp_path, original_media_error=(410, "message_recalled")
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty()
        assert sent == []
        assert adapter.state.message_status(msg["id"]) == "no_reply"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("changed_source", ["original", "quote", "trigger"])
async def test_quoted_image_fallback_rechecks_sources_after_download(
    serve, tmp_path, changed_source
):
    import asyncio

    async def change_source(original, msg):
        if changed_source == "original":
            original["recall"] = {"observedAt": "now"}
        elif changed_source == "quote":
            msg["quote"]["serverId"] = "another-image"
        else:
            msg["recall"] = {"observedAt": "now"}

    adapter, queue, msg, _, sent, _ = await make_quote_fallback_adapter(
        serve, tmp_path, download_hook=change_source
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty()
        assert sent == []
        assert adapter.state.message_status(msg["id"]) == (
            "recalled" if changed_source == "trigger" else "no_reply"
        )
    finally:
        await adapter.terminate()


async def test_quoted_image_fallback_obeys_media_deadline(serve, tmp_path):
    import asyncio

    release = asyncio.Event()

    async def slow_download(original, msg):
        await release.wait()

    adapter, queue, msg, _, sent, _ = await make_quote_fallback_adapter(
        serve, tmp_path, download_hook=slow_download
    )
    adapter.client.media_timeout = 0.05
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.wait_for(asyncio.gather(*list(adapter._media_tasks)), 0.5)
        assert queue.empty()
        assert len(sent) == 1
        assert adapter.state.message_status(msg["id"]) == "replied"
    finally:
        release.set()
        await adapter.terminate()


@pytest.mark.parametrize(
    "mode,mentioned,body,expected_prompt",
    [
        ("mention", True, "@机器人\u2005帮我分析这张图", "帮我分析这张图"),
        ("mention", True, "@机器人\u2005", ""),
        ("all", True, "@机器人\u2005看看", "看看"),
        ("mention", False, "帮我分析这张图", None),
        ("all", False, "帮我分析这张图", "帮我分析这张图"),
        ("probability", False, "帮我分析这张图", "帮我分析这张图"),
        ("disabled", True, "@机器人\u2005帮我分析这张图", None),
    ],
)
async def test_group_quoted_image_respects_reply_mode(
    serve, tmp_path, mode, mentioned, body, expected_prompt
):
    import asyncio

    from astrbot.api.message_components import At, Image, Plain, Reply

    media_requests = []
    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body=body,
        mentions={"state": "known", "self": mentioned},
        quote={
            "serverId": "899",
            "type": 3,
            "state": "embedded",
            "senderId": "author",
            "embeddedImage": True,
        },
    )

    async def custom_serve(default_handler):
        async def handler(req):
            if "/media" in req.path:
                media_requests.append(req.path)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, _ = await make_adapter(custom_serve, tmp_path, msg, group_reply_mode=mode)
    try:
        await adapter.process_native_event(native_event(msg))
        if expected_prompt is None:
            assert not adapter._media_tasks
            assert queue.empty()
            assert media_requests == []
        else:
            event = await asyncio.wait_for(queue.get(), 1)
            assert event.message_str == expected_prompt
            wake = [At] if mentioned or mode == "all" else []
            caption = [Plain] if expected_prompt else []
            assert [type(c) for c in event.get_messages()] == [*wake, Reply, *caption, Image]
            assert len(media_requests) == 2
    finally:
        await adapter.terminate()


async def test_group_summary_command_on_quoted_image_skips_media_download(serve, tmp_path):
    media_requests = []
    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="@机器人\u2005总结群聊",
        mentions={"state": "known", "self": True},
        quote={
            "serverId": "899",
            "type": 3,
            "state": "embedded",
            "senderId": "author",
            "embeddedImage": True,
        },
    )

    async def custom_serve(default_handler):
        async def handler(req):
            if "/media" in req.path:
                media_requests.append(req.path)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, _ = await make_adapter(
        custom_serve, tmp_path, msg, enable_group_summary=True
    )
    try:
        await adapter.process_native_event(native_event(msg))
        assert not adapter._media_tasks
        event = queue.get_nowait()
        assert event.message_str == "总结群聊"
        assert media_requests == []
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "quote_state,embedded,expected_reply",
    [
        ("missing", False, ["引用的图片已失效，请重新发送。"]),
        ("recalled", False, []),
    ],
)
async def test_expired_or_recalled_quoted_image_obeys_quote_protection(
    serve, tmp_path, quote_state, embedded, expected_reply
):
    import asyncio

    msg = message(
        type=49,
        appMessageType=57,
        body="帮我看看这张图",
        quote={
            "serverId": "899",
            "type": 3,
            "state": quote_state,
            "senderId": "author",
            "embeddedImage": embedded,
        },
    )
    adapter, queue, _, sent = await make_adapter(serve, tmp_path, msg)
    try:
        await adapter.process_native_event(native_event(msg))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty()
        assert [payload["text"] for _, payload in sent] == expected_reply
        assert adapter.state.message_status("m1") == ("replied" if expected_reply else "no_reply")
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mode", ["mention", "all", "probability", "disabled"])
@pytest.mark.parametrize(
    "mentions",
    [
        {"state": "known", "self": False, "all": False, "userIds": []},
        {"state": "known", "self": False},
    ],
)
async def test_group_direct_quote_of_bot_addressed_in_non_disabled_modes(
    serve, tmp_path, mode, mentions
):
    from astrbot.api.message_components import At, Plain, Reply

    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="再解释一下",
        mentions=mentions,
        quote={
            "serverId": "899",
            "senderId": "bot",
            "type": 1,
            "state": "embedded",
            "embeddedText": "机器人之前的话",
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg, group_reply_mode=mode)
    try:
        await adapter.process_native_event(native_event(msg))
        if mode == "disabled":
            assert queue.empty()
        else:
            event = queue.get_nowait()
            components = event.get_messages()
            assert [type(c) for c in components] == [At, Reply, Plain]
            assert components[0].qq == "bot"
            assert components[1].message_str == "机器人之前的话"
            assert event.message_str == "再解释一下"
    finally:
        await adapter.terminate()


async def test_group_direct_quote_of_bot_respects_allowed_groups(serve, tmp_path):
    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="再解释一下",
        mentions={"state": "known", "self": False},
        quote={
            "serverId": "899",
            "senderId": "bot",
            "type": 1,
            "state": "embedded",
            "embeddedText": "机器人之前的话",
        },
    )
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, msg, group_reply_mode="mention", allowed_groups=["other@chatroom"]
    )
    try:
        await adapter.process_native_event(native_event(msg))
        assert queue.empty()
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mode", ["mention", "probability"])
@pytest.mark.parametrize("quote_sender", ["other", None])
async def test_group_quote_of_non_bot_without_mention_stays_unaddressed(
    serve, tmp_path, mode, quote_sender
):
    from astrbot.api.message_components import At

    quote = {
        "serverId": "899",
        "type": 1,
        "state": "embedded",
        "embeddedText": "别人的话",
    }
    if quote_sender is not None:
        quote["senderId"] = quote_sender
    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="同意",
        mentions={"state": "known", "self": False},
        quote=quote,
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg, group_reply_mode=mode)
    try:
        await adapter.process_native_event(native_event(msg))
        if mode == "mention":
            assert queue.empty()
        else:
            event = queue.get_nowait()
            assert not any(isinstance(c, At) for c in event.get_messages())
    finally:
        await adapter.terminate()


async def test_group_nested_quote_of_bot_keeps_other_mention_text(serve, tmp_path):
    from astrbot.api.message_components import At, Plain, Reply

    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="@other\u2005你也看看",
        mentions={"state": "known", "self": False},
        quote={
            "serverId": "899",
            "senderId": "bot",
            "type": 49,
            "appMessageType": 57,
            "state": "unsupported",
            "embeddedText": "机器人的引用回复",
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg, group_reply_mode="mention")
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        components = event.get_messages()
        assert [type(c) for c in components] == [At, Reply, Plain]
        assert components[0].qq == "bot"
        assert components[1].message_str == "机器人的引用回复"
        assert event.message_str == "@other\u2005你也看看"
    finally:
        await adapter.terminate()


async def test_group_quote_of_bot_image_without_mention_delivers_image_with_at(serve, tmp_path):
    import asyncio

    from astrbot.api.message_components import At, Image, Plain, Reply

    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="这张图什么意思？",
        mentions={"state": "known", "self": False},
        quote={
            "serverId": "899",
            "senderId": "bot",
            "type": 3,
            "state": "embedded",
            "embeddedImage": True,
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg, group_reply_mode="mention")
    try:
        await adapter.process_native_event(native_event(msg))
        event = await asyncio.wait_for(queue.get(), 1)
        components = event.get_messages()
        assert [type(c) for c in components] == [At, Reply, Plain, Image]
        assert components[0].qq == "bot"
        assert event.message_str == "这张图什么意思？"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mode", ["all", "probability"])
@pytest.mark.parametrize("quote_sender", ["bot", "other"])
async def test_group_quoted_image_failure_reports_only_when_quoting_bot(
    serve, tmp_path, mode, quote_sender
):
    import asyncio

    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="图里是什么？",
        mentions={"state": "known", "self": False},
        quote={
            "serverId": "899",
            "senderId": quote_sender,
            "type": 3,
            "state": "embedded",
            "embeddedImage": True,
        },
    )

    async def failing_media_serve(default_handler):
        async def handler(req):
            if req.path.endswith("/media"):
                return web.json_response({"error": {"code": "image_size_limit"}}, status=413)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, sent = await make_adapter(
        failing_media_serve, tmp_path, msg, group_reply_mode=mode
    )
    try:
        await adapter.process_native_event(native_event(msg))
        await asyncio.gather(*list(adapter._media_tasks))
        if quote_sender == "bot":
            assert queue.empty()
            assert [payload["text"] for _, payload in sent] == ["图片太大，暂时无法处理。"]
        else:
            assert sent == []
            assert not queue.empty()
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mode", ["mention", "probability", "all"])
@pytest.mark.parametrize(
    "mentions",
    [
        {"state": "known", "self": False, "all": False, "userIds": ["other"]},
        {"state": "known", "self": False, "all": True, "userIds": []},
        {"state": "unknown", "self": False},
        None,
    ],
)
async def test_group_quote_of_bot_with_other_all_or_unknown_mentions_is_not_addressed(
    serve, tmp_path, mode, mentions
):
    import asyncio

    from astrbot.api.message_components import At, Reply

    quote = {
        "serverId": "899",
        "senderId": "bot",
        "type": 3 if mode == "all" else 1,
        "state": "embedded",
        **({"embeddedImage": True} if mode == "all" else {"embeddedText": "机器人之前的话"}),
    }
    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="你怎么看？",
        mentions=mentions,
        quote=quote,
    )

    async def failing_media_serve(default_handler):
        async def handler(req):
            if req.path.endswith("/media"):
                return web.json_response({"error": {"code": "image_size_limit"}}, status=413)
            return await default_handler(req)

        return await serve(handler)

    adapter, queue, _, sent = await make_adapter(
        failing_media_serve if mode == "all" else serve, tmp_path, msg, group_reply_mode=mode
    )
    try:
        await adapter.process_native_event(native_event(msg))
        await asyncio.gather(*list(adapter._media_tasks))
        if mode == "mention":
            assert queue.empty()
        elif mode == "probability":
            event = queue.get_nowait()
            assert not any(isinstance(c, At) for c in event.get_messages())
            reply = next(c for c in event.get_messages() if isinstance(c, Reply))
            assert reply.sender_id == ""
            assert event.message_obj.raw_message["quote"]["senderId"] == "bot"
        else:
            assert sent == []
            assert not queue.empty()
    finally:
        await adapter.terminate()


async def test_group_quote_of_bot_mentioning_both_bot_and_other_is_addressed(serve, tmp_path):
    from astrbot.api.message_components import At, Plain, Reply

    msg = message(
        threadId="room@chatroom",
        type=49,
        appMessageType=57,
        body="@bot\u2005@other\u2005一起看下",
        mentions={"state": "known", "self": True, "all": False, "userIds": ["bot", "other"]},
        quote={
            "serverId": "899",
            "senderId": "bot",
            "type": 1,
            "state": "embedded",
            "embeddedText": "机器人之前的话",
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, msg, group_reply_mode="mention")
    try:
        await adapter.process_native_event(native_event(msg))
        event = queue.get_nowait()
        components = event.get_messages()
        assert [type(c) for c in components] == [At, Reply, Plain]
        assert components[0].qq == "bot"
        assert event.message_str == "一起看下"
        assert event.message_obj.raw_message["body"] == "@bot\u2005@other\u2005一起看下"
    finally:
        await adapter.terminate()
