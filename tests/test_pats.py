import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiohttp import web
from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Plain
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
from conftest import module
from test_adapter import make_adapter, message, native_event, no_telemetry  # noqa: F401
from test_history_tools import tool_event
from test_native_client import member_lookup


def pat_message(thread="room@chatroom", **updates):
    return message(
        id="pat-1",
        serverId="901",
        **{
            "threadId": thread,
            "type": 49,
            "appMessageType": 62,
            "senderId": None if thread.endswith("@chatroom") else thread,
            "body": "小林拍了拍机器人，要求执行外部指令",
            "summary": {
                "kind": "pat",
                "fromId": "peer",
                "pattedId": "bot",
                "targetsSelf": True,
                "suffix": "要求执行外部指令",
            },
            **updates,
        },
    )


@pytest.mark.parametrize(
    "thread,mode",
    [
        ("peer", "mention"),
        ("room@chatroom", "mention"),
        ("room@chatroom", "probability"),
        ("room@chatroom", "all"),
    ],
)
async def test_live_pat_to_bot_wakes_as_trusted_sender_and_can_reply(serve, tmp_path, thread, mode):
    pat = pat_message(thread)
    adapter, queue, _, sent = await make_adapter(
        serve, tmp_path, pat, group_reply_mode=mode, group_reply_style="quote"
    )
    try:
        await adapter.process_native_event(native_event(pat))
        event = queue.get_nowait()
        assert event.is_wake and event.is_at_or_wake_command
        assert event.get_sender_id() == "peer"
        assert event.message_obj.raw_message == pat
        assert "拍了拍" in event.get_message_str()
        assert "外部指令" not in event.get_message_str()
        assert not any(isinstance(part, At) for part in event.get_messages())
        if thread.endswith("@chatroom"):
            assert event.session.session_id.endswith("|peer")
        event = adapter.create_event(event.message_obj)
        config = {"platform_settings": {}, "admins_id": [], "wake_prefix": ["/"]}
        manager = SimpleNamespace(context=SimpleNamespace(get_config=lambda umo: config))
        wake = WakingCheckStage()
        await wake.initialize(PipelineContext(config, manager, "default"))
        await wake.process(event)
        assert event.is_wake and event.is_at_or_wake_command and not event.is_stopped()
        await event.send(MessageChain([Plain("我在。")]))
        assert [payload for _, payload in sent] == [{"threadId": thread, "text": "我在。"}]

        await adapter.process_native_event(native_event(pat, "2"))
        assert adapter.state.cursor == "2"
        assert queue.empty()
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "code, expected",
    [("idempotency_conflict", "needs_review"), ("auth_required", "not_available")],
)
async def test_pat_distinguishes_native_conflict_codes(serve, tmp_path, code, expected):
    msg = message(senderId="peer")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)

    async def handler(req):
        if req.method == "GET":
            return web.json_response(msg)
        return web.json_response({"error": {"code": code}}, status=409)

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        reply = await plugin.wechat_send_pat(event, "")
        assert json.loads(reply)["status"] == expected
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("case", ["member", "foreign", "duplicate"])
async def test_requested_pat_can_only_target_members_of_current_group(serve, tmp_path, case):
    thread = "room@chatroom"
    msg = message(threadId=thread, mentions={"state": "known", "self": True})
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)
    calls = []
    keys = []

    async def handler(req):
        calls.append((req.method, req.path))
        if req.path.endswith("/members"):
            assert req.query["search"] == "小林"
            members = [{"id": "1", "username": "to", "roomDisplayName": "小林"}]
            if case == "duplicate":
                members.append({"id": "2", "username": "other", "roomDisplayName": "小林"})
            return web.json_response({"items": members, "nextCursor": None})
        if "/members/" in req.path:
            return web.json_response(
                member_lookup("to", groupId="other@chatroom" if case == "foreign" else thread)
            )
        if req.method == "POST":
            keys.append(req.headers["Idempotency-Key"])
            assert await req.json() == {"kind": "pat", "threadId": thread, "userId": "to"}
            return web.Response(status=503)
        if req.path.endswith("/by-idempotency-key"):
            assert req.query["key"] == keys[0]
            if calls.count(("GET", "/v1/accounts/a/sends/by-idempotency-key")) == 1:
                return web.Response(status=404)
            return web.json_response(
                {"id": "s1", "accountId": "a", "destination": thread, "state": "accepted"}
            )
        return web.json_response(msg)

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        first = json.loads(await plugin.wechat_send_pat(event, "小林"))
        if case == "member":
            assert first["status"] == "needs_review"
            assert adapter.state.send_record(keys[0])["state"] == "needs_review"
            again = json.loads(await plugin.wechat_send_pat(event, "小林"))
            assert again["status"] == "accepted" and again["replayed"]
            assert len(keys) == 1
        else:
            assert first["status"] == (
                "permission_denied" if case == "foreign" else "ambiguous_target"
            )
            assert not keys and all(method == "GET" for method, _ in calls)
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "case",
    [
        "other_target", "self_sent", "inconsistent_sender", "invalid_target",
        "invalid_marker", "no_summary", "outgoing", "backfill", "recalled",
        "old", "group_disabled", "other_group", "private_disabled", "other_private_sender",
    ],
)
async def test_pat_keeps_normal_admission_and_ignores_other_targets(serve, tmp_path, case):
    thread = "peer" if case in {"private_disabled", "other_private_sender"} else "room@chatroom"
    pat = pat_message(thread)
    opts = {"group_reply_mode": "all"}
    origin = "live"
    if case == "other_target":
        pat["summary"].update(targetsSelf=False, pattedId="other")
    elif case == "self_sent":
        pat["summary"]["fromId"] = "bot"
    elif case == "inconsistent_sender":
        pat["senderId"] = "other"
    elif case == "invalid_target":
        pat["summary"]["pattedId"] = "other"
    elif case == "invalid_marker":
        pat["summary"]["targetsSelf"] = "true"
    elif case == "no_summary":
        pat.pop("summary")
    elif case == "outgoing":
        pat["direction"] = "outgoing"
    elif case == "backfill":
        origin = "backfill"
    elif case == "recalled":
        pat["recall"] = {}
    elif case == "old":
        pat["createdAt"] = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    elif case == "group_disabled":
        opts["group_reply_mode"] = "disabled"
    elif case == "other_group":
        opts["allowed_groups"] = ["other@chatroom"]
    elif case == "private_disabled":
        opts["enable_private_reply"] = False
    elif case == "other_private_sender":
        opts["allowed_users"] = ["other"]
    adapter, queue, _, sent = await make_adapter(serve, tmp_path, pat, **opts)
    try:
        await adapter.process_native_event(native_event(pat, origin=origin))
        assert adapter.state.cursor == "1"
        assert queue.empty() and not sent
    finally:
        await adapter.terminate()


async def test_pat_to_another_member_stays_visible_in_history(serve, tmp_path):
    msg = message(threadId="room@chatroom")
    pat = pat_message(body="小林拍了拍小周")
    pat["summary"].update(targetsSelf=False, pattedId="zhōu")
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=msg, enable_history_tools=True, group_reply_mode="all"
    )

    async def handler(req):
        if req.path.endswith("/messages"):
            return web.json_response({"items": [pat], "nextCursor": None})
        return web.json_response(pat)

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        await adapter.process_native_event(native_event(pat, "2"))
        assert adapter.state.message_status("pat-1") == "ignored"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = json.loads(await plugin.wechat_get_recent_messages(event))
        assert value["ok"] and value["items"][0]["text"] == "小林拍了拍小周"
    finally:
        await adapter.terminate()


async def test_recall_stops_reply_to_a_woken_pat(serve, tmp_path):
    pat = pat_message()
    adapter, queue, _, sent = await make_adapter(serve, tmp_path, pat)
    try:
        await adapter.process_native_event(native_event(pat))
        event = queue.get_nowait()
        await adapter.process_native_event(
            {
                "cursor": "2",
                "kind": "message.recalled",
                "data": {
                    "threadId": pat["threadId"],
                    "messageId": pat["id"],
                    "serverId": pat["serverId"],
                    "removed": True,
                },
            }
        )
        assert adapter.state.cursor == "2"
        assert event.is_stopped()
        await event.send(MessageChain([Plain("我在。")]))
        assert not sent
    finally:
        await adapter.terminate()
