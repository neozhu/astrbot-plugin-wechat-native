import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from conftest import module
from test_adapter import make_adapter, message, native_event
from test_friend_requests import contact_operation


def card(**updates):
    return (
        message(
            id="card",
            serverId="901",
            type=42,
            body="<msg ticket='private-ticket'/>",
            summary={
                "kind": "contact_card",
                "cardKind": "personal",
                "nickname": "小林",
                "username": "wxid_lin",
                "recipientRef": "secret-reference",
            },
        )
        | updates
    )


async def deliver(adapter, queue, messages):
    async def detail(message_id):
        return messages[message_id]

    adapter.client.message = detail
    for i, raw in enumerate(messages.values(), 1):
        await adapter.process_native_event(native_event(raw, str(i)))
    return queue.get_nowait()


@pytest.mark.parametrize("thread", ["peer", "room@chatroom"])
async def test_passive_receipt_and_private_or_group_tools(serve, tmp_path, thread):
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, group_reply_mode="mention")
    item = card(threadId=thread)
    query = message(threadId=thread, mentions={"state": "known", "self": True})
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event = await deliver(adapter, queue, {"card": item, "m1": query})
        assert queue.empty() and event.message_obj.message_id == "m1"
        assert adapter.state.find_message_id(thread, "901") == "card"
        output = await plugin.wechat_read_contact_card(event)
        assert "secret-reference" not in output and "private-ticket" not in output
        data = json.loads(output)
        assert data["status"] == "ok" and data["canAddFriend"] is True
        assert data["relationship"] == "non_contact"
        assert (
            json.loads(await plugin.wechat_send_contact_card(event, "wxid_lin"))["status"]
            == "permission_denied"
        )
        for _ in range(2):
            assert json.loads(await plugin.wechat_send_contact_card(event))["status"] == "accepted"
        assert len(posts) == 1
        assert posts[0][0]
        assert posts[0][1] == {"kind": "contact_card", "threadId": thread, "contactId": "self"}
    finally:
        await adapter.terminate()


async def test_quote_recent_scope_recall_and_ambiguity(serve, tmp_path):
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, group_reply_mode="all")
    item = card(threadId="room@chatroom")
    other = card(id="other", serverId="902", threadId=item["threadId"], senderId="other")
    second = card(id="second", serverId="903", threadId=item["threadId"])
    foreign = card(id="foreign", serverId="904")
    query = message(threadId=item["threadId"])
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        messages = {m["id"]: m for m in (item, other, second, foreign, query)}
        event = await deliver(adapter, queue, messages)
        assert (
            json.loads(await plugin.wechat_read_contact_card(event))["status"] == "ambiguous_card"
        )
        assert (
            json.loads(await plugin.wechat_read_contact_card(event, "foreign"))["status"]
            == "card_not_found"
        )
        raw = event.message_obj.raw_message
        raw.update(
            type=49, appMessageType=57, quote={"type": 42, "serverId": "902", "senderId": "other"}
        )
        assert json.loads(await plugin.wechat_read_contact_card(event))["messageId"] == "other"
        raw["quote"]["senderId"] = "user"
        assert (
            json.loads(await plugin.wechat_read_contact_card(event))["status"] == "card_not_found"
        )
        await adapter.process_native_event(
            {
                "cursor": "6",
                "kind": "message.recalled",
                "data": {"threadId": item["threadId"], "serverId": "901", "messageId": "card"},
            }
        )
        assert (
            json.loads(await plugin.wechat_read_contact_card(event, "card"))["status"]
            == "card_not_found"
        )
        raw.pop("quote")
        assert json.loads(await plugin.wechat_read_contact_card(event))["messageId"] == "second"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("lost_receipt", [False, True])
async def test_friend_ref_is_refreshed_and_never_resubmitted(serve, tmp_path, lost_receipt):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    item = card()
    query = message()
    plugin = object.__new__(module("main").WeChatNativePlugin)
    posts = []

    async def admin_api(req):
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        if req.method == "POST":
            assert req.path.endswith("/contact-requests")
            posts.append(await req.json())
            assert req.headers["Idempotency-Key"]
            return web.json_response(
                {} if lost_receipt else contact_operation("send_request"),
                status=503 if lost_receipt else 200,
            )
        assert req.path.endswith("/contact-mutations/by-idempotency-key")
        return web.json_response({}, status=404)

    try:
        event = await deliver(adapter, queue, {"card": item, "m1": query})
        adapter.admin_client.api_url = await serve(admin_api) + "/v1"
        assert (
            json.loads(await plugin.wechat_add_friend_from_card(event, message="你好"))["status"]
            == "permission_denied"
        )
        event.role = "admin"
        assert (
            json.loads(await plugin.wechat_add_friend_from_card(event))["status"]
            == "invalid_request"
        )
        reads = []

        async def detail(message_id):
            reads.append(message_id)
            return card(summary=item["summary"] | {"recipientRef": f"fresh-ref-{len(reads)}"})

        adapter.client.message = detail
        status = "needs_review" if lost_receipt else "submitted"
        assert (
            json.loads(await plugin.wechat_add_friend_from_card(event, message="你好"))["status"]
            == status
        )
        output = await plugin.wechat_add_friend_from_card(event, message="你好")
        assert "fresh-ref" not in output
        assert json.loads(output)["status"] == (
            "needs_review" if lost_receipt else "already_submitted"
        )
        assert posts == [{"recipientRef": "fresh-ref-2", "message": "你好"}]
        assert all(m == "card" for m in reads)
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "kind,extra,status",
    [
        ("personal", {"contactId": "wxid_lin"}, "already_contact"),
        ("personal", {"isSelf": True}, "card_not_actionable"),
        ("official_account", {}, "card_not_actionable"),
        ("personal", {"recipientRef": None}, "stale_reference"),
    ],
)
async def test_friend_refusal_does_not_submit(serve, tmp_path, kind, extra, status):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, queue, _, posts = await make_adapter(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    item = card()
    item["summary"].update(cardKind=kind, **extra)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event = await deliver(adapter, queue, {"card": item, "m1": message()})
        event.role = "admin"
        output = await plugin.wechat_add_friend_from_card(event, message="你好")
        assert json.loads(output)["status"] == status
        assert not posts
    finally:
        await adapter.terminate()


async def test_send_unknown_uses_original_key_for_reads_only(serve, tmp_path):
    adapter, queue, _, _ = await make_adapter(serve, tmp_path)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    requests = []

    async def handler(req):
        if req.method == "POST":
            requests.append(("POST", req.headers["Idempotency-Key"]))
            assert await req.json() == {
                "kind": "contact_card",
                "threadId": "peer",
                "contactId": "gh_example",
            }
            return web.json_response({}, status=503)
        requests.append(("GET", req.query["key"]))
        assert req.path.endswith("/sends/by-idempotency-key")
        return web.json_response({}, status=404)

    try:
        event = await deliver(adapter, queue, {"m1": message()})
        event.role = "admin"
        adapter.client.api_url = await serve(handler) + "/v1"
        for invalid in ("room@chatroom", "wxid_x@stranger", "wxid_x@openim", "name"):
            assert (
                json.loads(await plugin.wechat_send_contact_card(event, invalid))["status"]
                == "invalid_request"
            )
        for _ in range(2):
            assert (
                json.loads(await plugin.wechat_send_contact_card(event, "gh_example"))["status"]
                == "needs_review"
            )
        assert [method for method, _ in requests] == ["POST", "GET", "GET"]
        assert len({key for _, key in requests}) == 1
    finally:
        await adapter.terminate()


async def test_consumers_use_only_same_sender_and_logout_clears_recent(serve, tmp_path):
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, group_reply_mode="all")
    plugin = object.__new__(module("main").WeChatNativePlugin)
    thread = "room@chatroom"
    try:
        event = await deliver(
            adapter,
            queue,
            {
                "card": card(threadId=thread),
                "other": card(id="other", serverId="902", threadId=thread, senderId="other"),
                "m1": message(threadId=thread),
            },
        )
        output = json.loads(await plugin.wechat_read_contact_card(event))
        assert output["messageId"] == "card"
        await adapter.process_native_event(
            {
                "cursor": "4",
                "kind": "account.updated",
                "data": {"accountId": "a", "authentication": "logged_out"},
            }
        )
        assert (
            json.loads(await plugin.wechat_read_contact_card(event))["status"] == "card_not_found"
        )
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("enabled", [False, True])
async def test_disabled_or_old_native_keeps_ordinary_messages(serve, tmp_path, enabled):
    from astrbot.api.provider import ProviderRequest
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.provider.register import llm_tools

    adapter, queue, _, posts = await make_adapter(serve, tmp_path, enable_contact_cards=enabled)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    names = {"wechat_read_contact_card", "wechat_send_contact_card", "wechat_add_friend_from_card"}
    try:
        event = await deliver(adapter, queue, {"card": card(), "m1": message()})
        adapter.contact_cards.set_native_version({"version": {"version": "3.4.1"}})
        assert event.message_obj.message_id == "m1" and queue.empty()
        req = ProviderRequest(func_tool=ToolSet([llm_tools.get_func(name) for name in names]))
        await plugin.scope_contact_card_tools(event, req)
        visible = {tool.name for tool in req.func_tool.tools} if req.func_tool else set()
        assert visible == (names - {"wechat_add_friend_from_card"} if enabled else set())
        output = json.loads(await plugin.wechat_send_contact_card(event))
        assert output["status"] == ("unsupported_version" if enabled else "not_available")
        assert not posts
    finally:
        await adapter.terminate()


async def test_stale_reference_and_recall_during_detail(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    item = card()
    plugin = object.__new__(module("main").WeChatNativePlugin)
    posts = []

    async def expired(req):
        posts.append(req.method)
        return web.json_response({"error": {"code": "stale_recipient_reference"}}, status=400)

    try:
        event = await deliver(adapter, queue, {"card": item, "m1": message()})
        event.role = "admin"
        adapter.admin_client.api_url = await serve(expired) + "/v1"
        output = await plugin.wechat_add_friend_from_card(event, message="你好")
        assert json.loads(output)["status"] == "stale_reference"

        async def detail(message_id):
            await adapter.process_native_event(
                {
                    "cursor": "3",
                    "kind": "message.recalled",
                    "data": {"threadId": "peer", "serverId": "901", "messageId": message_id},
                }
            )
            return item

        adapter.client.message = detail
        output = await plugin.wechat_add_friend_from_card(event, "card", message="你好")
        assert json.loads(output)["status"] == "card_not_found"
        assert posts == ["POST"]
    finally:
        await adapter.terminate()


async def test_expired_recent_card_requires_explicit_reference(serve, tmp_path):
    from dataclasses import replace

    adapter, queue, _, _ = await make_adapter(serve, tmp_path)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event = await deliver(adapter, queue, {"card": card(), "m1": message()})
        thread, source, stamp, summary = adapter.contact_cards.recent["card"]
        adapter.native_config = replace(adapter.native_config, contact_card_context_ttl_seconds=1)
        adapter.contact_cards.recent["card"] = (thread, source, stamp - 2, summary)
        assert (
            json.loads(await plugin.wechat_read_contact_card(event))["status"] == "card_not_found"
        )
        assert json.loads(await plugin.wechat_read_contact_card(event, "card"))["status"] == "ok"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "text,enabled,expected",
    [
        ("发一下你的微信名片，", True, True),
        ("把你的微信名片发给我", True, True),
        ("发一下你的微信名片", False, False),
        ("发一下你的微信名片，再介绍一下你自己", True, False),
        ("如果我说发一下你的微信名片，你会怎么回复？", True, False),
    ],
)
async def test_plain_self_card_request_sends_only_one_card(
    serve, tmp_path, text, enabled, expected
):
    raw = message(body=text)
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, raw)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event = await deliver(adapter, queue, {"m1": raw})
        req = self_card_request(enabled)
        await plugin.scope_contact_card_tools(event, req)
        assert event.is_stopped() is expected
        if expected:
            assert event.get_result().chain == []
            assert [payload for _, payload in posts] == [
                {"kind": "contact_card", "threadId": "peer", "contactId": "self"}
            ]
        else:
            assert not posts
    finally:
        await adapter.terminate()


def self_card_request(enabled=True):
    from dataclasses import replace

    from astrbot.api.provider import ProviderRequest
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.provider.register import llm_tools

    tool = replace(
        llm_tools.get_func("wechat_send_contact_card"),
        handler_module_path=module("main").__name__,
    )
    return ProviderRequest(func_tool=ToolSet([tool]) if enabled else None)


@pytest.mark.parametrize("card_status", [200, 503])
async def test_plain_self_card_failure_has_one_feedback_message(serve, tmp_path, card_status):
    raw = message(body="发一下你的微信名片")
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    posts = []

    async def handler(req):
        if req.method == "GET":
            assert req.path.endswith("/sends/by-idempotency-key")
            return web.json_response({}, status=404)
        payload = await req.json()
        posts.append(payload)
        card_send = payload.get("kind") == "contact_card"
        return web.json_response(
            {
                "id": "card-send" if card_send else "feedback",
                "state": "failed" if card_send else "accepted",
                "accountId": "a",
                "destination": "peer",
            },
            status=card_status if card_send else 200,
        )

    try:
        event = await deliver(adapter, queue, {"m1": raw})
        adapter.client.api_url = await serve(handler) + "/v1"
        await plugin.scope_contact_card_tools(event, self_card_request())
        assert event.is_stopped()
        assert posts[0] == {"kind": "contact_card", "threadId": "peer", "contactId": "self"}
        expected = "操作结果暂时无法确认，请勿重复提交" if card_status == 503 else "操作未能完成"
        assert posts[1:] == [{"threadId": "peer", "text": expected}]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "body,mentioned,provider_prefix,direct",
    [
        ("@机器人\u2005发一下你的微信名片", True, "", True),
        ("@机器人 发一下你的微信名片", True, "", True),
        ("@机器人\u00a0发一下你的微信名片", True, "", True),
        ("发一下你的微信名片 @机器人", True, "", True),
        ("@机器人\u2005chat 发一下你的微信名片", True, "chat", True),
        ("@机器人 发一下你的微信名片", False, "", False),
        ("@机器人 先发点文字，再发一下你的微信名片", True, "", False),
    ],
)
async def test_group_self_card_request_with_wake_text(
    serve, tmp_path, body, mentioned, provider_prefix, direct
):
    thread = "room@chatroom"
    raw = message(threadId=thread, body=body, mentions={"state": "known", "self": mentioned})
    group_mode = "mention" if mentioned else "all"
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, raw, group_reply_mode=group_mode)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event = await deliver(adapter, queue, {"m1": raw})
        if provider_prefix:
            event.set_extra("_consumed_provider_prefix", provider_prefix)
        await plugin.scope_contact_card_tools(event, self_card_request())
        assert event.is_stopped() is direct
        expected = {"kind": "contact_card", "threadId": thread, "contactId": "self"}
        assert [payload for _, payload in posts] == ([expected] if direct else [])
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "mode,prefix,mentioned,allowed_groups,admitted,sends_card",
    [
        ("mention", "", True, [], True, True),
        ("mention", "kafka", False, [], False, False),
        ("all", "", False, [], True, True),
        ("all", "", True, ["other@chatroom"], False, False),
        ("probability", "", True, [], True, True),
        ("probability", "kafka", False, [], True, True),
        ("probability", "", False, [], True, False),
        ("disabled", "", True, [], False, False),
    ],
)
async def test_group_card_send_follows_astrbot_wake(
    serve, tmp_path, mode, prefix, mentioned, allowed_groups, admitted, sends_card
):
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.waking_check.stage import WakingCheckStage

    thread = "room@chatroom"
    mention = "@机器人\u2005" if mentioned else ""
    raw = message(
        threadId=thread,
        body=f"{mention}{prefix}发一下你的微信名片",
        mentions={"state": "known", "self": mentioned},
    )
    adapter, queue, _, posts = await make_adapter(
        serve, tmp_path, raw, group_reply_mode=mode, allowed_groups=allowed_groups
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        await adapter.process_native_event(native_event(raw))
        assert queue.empty() is not admitted
        if admitted:
            event = queue.get_nowait()
            config = {"platform_settings": {}, "admins_id": [], "wake_prefix": ["kafka"]}
            manager = SimpleNamespace(context=SimpleNamespace(get_config=lambda umo: config))
            wake = WakingCheckStage()
            await wake.initialize(PipelineContext(config, manager, "default"))
            await wake.process(event)
            assert event.is_stopped() is not sends_card
            await plugin.scope_contact_card_tools(event, self_card_request())
            assert event.is_stopped()
        expected = {"kind": "contact_card", "threadId": thread, "contactId": "self"}
        assert [payload for _, payload in posts] == ([expected] if sends_card else [])
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "username,ref,can_add",
    [
        ("corp@openim", "native-ref", True),
        ("corp@openim", None, False),
        ("wxid_lin", "native-ref", False),
    ],
)
async def test_wecom_card_read_requires_the_confirmed_type_identity_and_reference(
    serve, tmp_path, username, ref, can_add
):
    adapter, queue, _, _ = await make_adapter(serve, tmp_path)
    adapter.client.native_version = (4, 2, 0)
    item = card(type=66)
    item["summary"].update(cardKind="wecom", username=username, recipientRef=ref)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        event = await deliver(adapter, queue, {"card": item, "m1": message()})
        output = await plugin.wechat_read_contact_card(event)
        assert "native-ref" not in output
        assert json.loads(output)["canAddFriend"] is can_add
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "wecom_outcome,projection,initial,repeat",
    [
        ("added", "awaiting_contact_sync", "success", "already_contact"),
        ("request_sent", "complete", "submitted", "already_submitted"),
    ],
)
async def test_wecom_cards_for_the_same_contact_use_one_verified_admission(
    serve, tmp_path, wecom_outcome, projection, initial, repeat
):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 2, 0)
    item = card(type=66)
    item["summary"].update(cardKind="wecom", username="corp@openim")
    second = card(id="second", serverId="902", type=66, summary=item["summary"].copy())
    cards = {entry["id"]: entry for entry in (item, second)}
    reads, posts = [], []

    async def native(req):
        if req.path.endswith("/contacts/corp@openim"):
            assert req.headers["Authorization"] == "Bearer fake"
            return web.json_response(
                {"id": "corp@openim", "username": "corp@openim", "relation": "non_contact"}
            )
        if req.method == "GET":
            target = req.path.rsplit("/", 1)[-1]
            reads.append(target)
            row = cards[target]
            return web.json_response(
                row | {"summary": row["summary"] | {"recipientRef": f"fresh-{len(reads)}"}}
            )
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        assert req.headers["Idempotency-Key"].startswith("astrbot-friend-")
        assert req.path == "/v1/accounts/a/contact-requests"
        posts.append(await req.json())
        return web.json_response(
            contact_operation(
                "send_request",
                peerId="corp@openim",
                wecomOutcome=wecom_outcome,
                profileProjection=projection,
            )
        )

    try:
        event = await deliver(adapter, queue, cards | {"m1": message()})
        event.role = "admin"
        del adapter.client.message
        adapter.client.api_url = adapter.admin_client.api_url = (await serve(native)) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        first = json.loads(await plugin.wechat_add_friend_from_card(event, "card", "你好"))
        assert first["status"] == initial and first["wecomOutcome"] == wecom_outcome
        assert first["syncPending"] is (projection == "awaiting_contact_sync")
        assert (
            json.loads(await plugin.wechat_add_friend_from_card(event, "second", "你好"))["status"]
            == repeat
        )
        assert posts == [{"recipientRef": "fresh-2", "message": "你好"}]
    finally:
        await adapter.terminate()
