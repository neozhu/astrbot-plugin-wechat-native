import json

import pytest
from aiohttp import web
from conftest import module
from test_adapter import make_adapter, message, native_event
from test_history_tools import tool_event

ROOM = "room@chatroom"
STARTER = "请按格式参与接龙。"


def request_message(**updates):
    return message(
        **{"threadId": ROOM, "mentions": {"state": "known", "self": True}, **updates}
    )


def note(message_id, server_id, note_id, *entries, **updates):
    return message(
        id=message_id,
        serverId=server_id,
        type=49,
        appMessageType=53,
        **{
            "threadId": ROOM,
            "summary": {
                "kind": "group_note",
                "noteId": note_id,
                "authorId": "bot",
                "title": "周五聚餐",
                "entries": [{"senderId": sender, "text": text} for sender, text in entries],
            },
            **updates,
        },
    )


async def test_start_posts_one_native_group_note_and_reuses_reply_receipt(serve, tmp_path):
    msg = request_message()
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)
    calls = []

    async def handler(req):
        calls.append((req.method, req.path))
        if req.method == "POST":
            assert req.headers["Idempotency-Key"].startswith("astrbot-group-note-")
            assert await req.json() == {
                "kind": "group_note",
                "threadId": ROOM,
                "title": "周五聚餐",
                "format": "姓名 + 人数",
                "extra": "今晚八点截止",
                "text": STARTER,
            }
            return web.json_response(
                {"id": "send-1", "accountId": "a", "destination": ROOM, "state": "queued"},
                status=202,
            )
        if req.path.endswith("/sends/send-1"):
            return web.json_response(
                {"id": "send-1", "accountId": "a", "destination": ROOM, "state": "accepted"}
            )
        return web.json_response(msg)

    adapter.client.api_url = await serve(handler) + "/v1"
    adapter.client.poll_interval = 0.001
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for _ in range(2):
            value = json.loads(
                await plugin.wechat_start_group_note(
                    event, "周五聚餐", "姓名 + 人数", "今晚八点截止"
                )
            )
            assert value["ok"] and value["status"] == "accepted"
            assert "接龙" in value["message"]
        assert calls == [
            ("GET", "/v1/accounts/a/messages/m1"),
            ("POST", "/v1/accounts/a/sends"),
            ("GET", "/v1/accounts/a/sends/send-1"),
        ]
    finally:
        await adapter.terminate()


async def test_group_note_uncertainty_keeps_original_intent_and_checks_by_key(serve, tmp_path):
    msg = request_message()
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)
    writes, queries = [], []

    async def handler(req):
        if req.method == "POST":
            writes.append(req.headers["Idempotency-Key"])
            return web.Response(status=503)
        if req.path.endswith("/by-idempotency-key"):
            queries.append(req.query["key"])
            if len(queries) == 1:
                return web.Response(status=404)
            return web.json_response(
                {"id": "send-1", "accountId": "a", "destination": ROOM, "state": "accepted"}
            )
        return web.json_response(msg)

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        first = json.loads(await plugin.wechat_start_group_note(event, "周五聚餐"))
        assert first["status"] == "needs_review"
        second = json.loads(await plugin.wechat_start_group_note(event, "改过的标题"))
        assert second["status"] == "accepted" and second["replayed"]
        assert len(writes) == 1 and queries == [writes[0], writes[0]]
    finally:
        await adapter.terminate()


async def test_stats_uses_newest_copy_of_quoted_note_and_counts_only_clear_numbers(serve, tmp_path):
    old = note("old", "890", "same", ("bot", STARTER), ("lin", "小林 2 人"))
    latest = note(
        "new", "899", "same",
        ("bot", STARTER), ("lin", "小林 2 人"), ("zhou", "小周"), ("li", "老李 3 人"),
    )
    unrelated = note("unrelated", "900", "other", ("other", "另一个接龙 5 人"))
    msg = request_message(
        type=49,
        appMessageType=57,
        quote={
            "type": 49,
            "appMessageType": 53,
            "serverId": "890",
            "state": "embedded",
        },
    )
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)
    queries = []

    async def handler(req):
        if req.path.endswith("/messages/m1"):
            return web.json_response(msg)
        assert req.path == f"/v1/accounts/a/threads/{ROOM}/messages"
        queries.append(req.query.get("cursor"))
        if req.query.get("cursor"):
            return web.json_response({"items": [old], "nextCursor": None})
        return web.json_response({"items": [unrelated, latest], "nextCursor": "next"})

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = json.loads(await plugin.wechat_group_note_stats(event))
        assert value["ok"]
        assert value["title"] == "周五聚餐"
        assert value["entryCount"] == 3
        assert value["confirmedPeople"] == 5
        assert value["unspecifiedCount"] == 1
        assert value["dataOnly"]
        assert queries == [None, "next"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("case", ["unmentioned", "private", "invalid_title"])
async def test_group_note_rejects_requests_outside_the_explicit_group_flow(serve, tmp_path, case):
    options = {}
    if case == "unmentioned":
        options["mentions"] = {"state": "known", "self": False}
    if case == "private":
        options["threadId"] = "peer"
    msg = request_message(**options)
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg, group_reply_mode="all")
    calls = []

    async def handler(req):
        calls.append(req.path)
        return web.json_response(msg)

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        title = "不合法]]>标题" if case == "invalid_title" else "周五聚餐"
        value = json.loads(await plugin.wechat_start_group_note(event, title))
        expected = {
            "unmentioned": "permission_denied",
            "private": "not_in_group_chat",
            "invalid_title": "invalid_request",
        }
        assert value["status"] == expected[case] and not calls
        if case != "invalid_title":
            stats = json.loads(await plugin.wechat_group_note_stats(event))
            assert stats["status"] == expected[case] and not calls
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("case", ["same_title", "foreign", "recalled_quote"])
async def test_group_note_stats_rejects_an_unverified_target(serve, tmp_path, case):
    old = note("old", "890", "first", ("lin", "小林 2 人"))
    newest = note("new", "899", "second", ("li", "老李 3 人"))
    if case == "foreign":
        newest["threadId"] = "foreign@chatroom"
    msg = request_message()
    if case == "recalled_quote":
        msg.update(
            type=49,
            appMessageType=57,
            quote={"type": 49, "appMessageType": 53, "serverId": "890", "state": "embedded"},
        )
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)

    async def handler(req):
        if req.path.endswith("/messages/m1"):
            return web.json_response(dict(msg, quote=dict(msg["quote"], state="recalled")))
        return web.json_response({"items": [newest, old], "nextCursor": None})

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = json.loads(await plugin.wechat_group_note_stats(event, "周五聚餐"))
        assert value["status"] == {
            "same_title": "ambiguous_target",
            "foreign": "not_available",
            "recalled_quote": "permission_denied",
        }[case]
        assert "confirmedPeople" not in value
    finally:
        await adapter.terminate()


async def test_group_note_stats_leaves_unclear_headcounts_out_of_total(serve, tmp_path):
    msg = request_message()
    raw = note(
        "note", "901", "same",
        ("a", "小林 两人"),
        ("b", "小周，人数：3"),
        ("c", "小张 + ２ 人"),
        ("d", "小李 2 - 3 人"),
        ("e", "小王 约4人"),
        ("f", "小明 2大1小"),
        ("g", "小路 1.5 人"),
        ("h", "小唐"),
    )
    adapter, event, _ = await tool_event(serve, tmp_path, msg=msg)

    async def handler(req):
        if req.path.endswith("/messages/m1"):
            return web.json_response(msg)
        return web.json_response({"items": [raw], "nextCursor": None})

    adapter.client.api_url = await serve(handler) + "/v1"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = json.loads(await plugin.wechat_group_note_stats(event, "周五聚餐"))
        assert value["status"] == "success"
        assert value["confirmedPeople"] == 7
        assert value["entryCount"] == 8
        assert value["unspecifiedCount"] == 5
    finally:
        await adapter.terminate()


async def test_continuations_do_not_wake_even_in_all_mode(serve, tmp_path):
    raw = note("note", "905", "same", ("lin", "小林 2 人"))
    adapter, queue, _, sent = await make_adapter(serve, tmp_path, raw, group_reply_mode="all")
    try:
        await adapter.process_native_event(native_event(raw))
        assert adapter.state.cursor == "1"
        assert queue.empty() and not sent
    finally:
        await adapter.terminate()
