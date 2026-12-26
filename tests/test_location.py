import json

import pytest
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Location, Plain
from astrbot.core.platform.astr_message_event import event_context
from conftest import module
from test_adapter import make_adapter, message, native_event


def pin(**changes):
    return dict(
        {"name": "公园", "latitude": 0, "longitude": 121.5, "coordinateSystem": "wgs84"}, **changes
    )


@pytest.mark.parametrize(
    "mode,mentioned,allowed",
    [
        ("mention", False, False),
        ("mention", True, True),
        ("all", False, True),
        ("probability", False, True),
        ("disabled", True, False),
    ],
)
async def test_location_roundtrip(serve, tmp_path, mode, mentioned, allowed):
    raw = message(type=48, body=None, location=pin(), threadId="room@chatroom")
    raw["mentions"]["self"] = mentioned
    adapter, queue, _, sent = await make_adapter(
        serve, tmp_path, raw, enable_location=True, group_reply_mode=mode
    )
    adapter.client.native_version = (4, 16, 0)
    try:
        await adapter.process_native_event(native_event(raw))
        assert queue.empty() is not allowed
        if allowed:
            event = queue.get_nowait()
            loc = next(c for c in event.message_obj.message if isinstance(c, Location))
            assert (loc.title, loc.lat, loc.lon) == ("公园", 0, 121.5)
            assert "公园" in event.message_str
            if mode == "probability":
                event.is_wake = True
            await event.send(MessageChain(chain=[loc]))
            assert sent[0][1] == dict(pin(), kind="location", threadId="room@chatroom")
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mode", ["disabled", "outside", "mention", "probability", "im"])
async def test_location_blocks_unapproved_group_paths(serve, tmp_path, mode):
    from types import SimpleNamespace

    room = "room@im.chatroom" if mode == "im" else "room@chatroom"
    raw = message(threadId=room, type=48, location=pin())
    if mode == "mention":
        raw.update(type=49, appMessageType=57, quote=dict(type=1, senderId="bot", serverId="800"))
    adapter, queue, _, sent = await make_adapter(
        serve,
        tmp_path,
        raw,
        enable_location=True,
        group_reply_mode={"im": "disabled", "outside": "all"}.get(mode, mode),
        allowed_groups=["other@chatroom"] if mode == "outside" else [],
    )
    adapter.client.native_version = (4, 16, 0)
    chain = MessageChain([Plain("first"), Location(lat=1, lon=2, title="test")])
    try:
        await adapter.process_native_event(native_event(raw))
        if mode in {"mention", "probability"}:
            event = queue.get_nowait()
            with pytest.raises(ValueError):
                await event.send(chain)
        else:
            assert queue.empty()
            kind = "private" if mode == "im" else "group"
            session = SimpleNamespace(session_id=f"a|{kind}|{room}", platform_id="native-a")
            with pytest.raises(ValueError):
                await adapter.send_by_session(session, chain)
        assert not sent
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("change", ["deleted", "senderId", "recall", "valid", "other_session"])
async def test_location_session_rechecks_trigger(serve, tmp_path, change):
    from types import SimpleNamespace

    adapter, queue, raw, sent = await make_adapter(serve, tmp_path, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        session = event.session
        if change == "other_session":
            session = SimpleNamespace(session_id="a|private|other", platform_id="native-a")
        elif change != "valid":
            raw[change] = {"deleted": True, "senderId": "other", "recall": {}}[change]
        chain = MessageChain([Plain("first"), Location(lat=1, lon=2, title="test")])
        with event_context(event):
            if change in {"valid", "recall"}:
                await adapter.send_by_session(session, chain)
            else:
                with pytest.raises(ValueError):
                    await adapter.send_by_session(session, chain)
        assert len(sent) == (2 if change == "valid" else 0)
    finally:
        await adapter.terminate()


async def test_session_location_rechecks_recalled_quote_before_first_part(serve, tmp_path):
    from aiohttp import web

    raw = message(
        type=49,
        appMessageType=57,
        quote=dict(type=1, senderId="user", serverId="899", state="embedded"),
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    posts = []

    async def handler(req):
        if req.method == "POST":
            posts.append(req.path)
            return web.json_response(
                dict(id="s1", state="accepted", accountId="a", destination="peer")
            )
        if req.path.endswith("/original"):
            return web.json_response(message(id="original", serverId="899", recall={}))
        return web.json_response(raw)

    try:
        adapter.state.accept("1", "original", "peer", "899", "ignored")
        await adapter.process_native_event(native_event(raw, "2"))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(handler) + "/v1"
        with event_context(event):
            await adapter.send_by_session(
                event.session, MessageChain([Plain("first"), Location(lat=1, lon=2, title="test")])
            )
        assert not posts
    finally:
        await adapter.terminate()


async def test_location_tool_validates_and_sends_once(serve, tmp_path):
    adapter, queue, raw, sent = await make_adapter(serve, tmp_path, enable_location=True)
    adapter.client.native_version = (4, 15, 0)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for lat in (91, True, float("nan")):
            assert (
                json.loads(await plugin.wechat_send_location(event, "公园", lat, 120))["status"]
                == "invalid_request"
            )
        with pytest.raises(ValueError):
            await adapter.send_by_session(
                event.session,
                MessageChain(chain=[Plain("first"), Location(lat=91, lon=120, title="bad")]),
            )
        for _ in range(2):
            reply = json.loads(
                await plugin.wechat_send_location(
                    event, "公园", 0, 121.5, coordinate_system="gcj02"
                )
            )
            assert reply["status"] == "accepted"
            assert reply["message"] == "位置发送请求已受理。"
        changed = await plugin.wechat_send_location(event, "另一地点", 12, 100)
        assert json.loads(changed)["status"] == "invalid_request"
        assert [p for _, p in sent] == [
            dict(pin(coordinateSystem="gcj02"), threadId="peer", kind="location")
        ]
    finally:
        await adapter.terminate()


async def test_location_quote_uses_same_room_original(serve, tmp_path):
    raw = message(type=48, location=pin(), threadId="room@chatroom")
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    try:
        await adapter.process_native_event(native_event(raw))
        assert queue.empty()
        reply = message(
            id="r",
            serverId="901",
            threadId=raw["threadId"],
            type=49,
            appMessageType=57,
            quote={"type": 48, "senderId": "user", "serverId": "900", "state": "unsupported"},
        )
        reply["mentions"]["self"] = True
        from aiohttp import web

        async def handler(req):
            return web.json_response(raw if req.path.endswith("/m1") else reply)

        adapter.client.api_url = await serve(handler) + "/v1"
        await adapter.process_native_event(native_event(reply, "2"))
        from astrbot.api.message_components import Reply

        assert (
            "公园"
            in next(
                c for c in queue.get_nowait().message_obj.message if isinstance(c, Reply)
            ).message_str
        )
    finally:
        await adapter.terminate()


async def test_expired_location_receipt_does_not_resubmit(serve, tmp_path):
    from aiohttp import web

    adapter, queue, raw, _ = await make_adapter(serve, tmp_path, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    keys = []

    async def handler(req):
        if req.path.endswith("/m1"):
            return web.json_response(raw)
        if req.method == "POST":
            keys.append(("POST", req.headers["Idempotency-Key"]))
            return web.Response(status=503)
        keys.append(("GET", req.query["key"]))
        return web.json_response({"error": {"code": "idempotency_key_expired"}}, status=410)

    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for _ in range(2):
            value = json.loads(await plugin.wechat_send_location(event, "地点", 0, 0))
            assert value["status"] == "needs_review"
        assert [m for m, _ in keys] == ["POST", "GET", "GET"]
        assert len({k for _, k in keys}) == 1
    finally:
        await adapter.terminate()


async def test_location_mixed_chain_keeps_partial_receipt(serve, tmp_path):
    from aiohttp import web

    adapter, queue, raw, _ = await make_adapter(serve, tmp_path, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    submissions = []

    async def handler(req):
        if req.method == "GET":
            return web.json_response(raw)
        submissions.append(await req.json())
        if len(submissions) > 1:
            return web.Response(status=403)
        return web.json_response(dict(id="s1", state="accepted", accountId="a", destination="peer"))

    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(handler) + "/v1"
        with pytest.raises(module("native_client").NativeAPIError):
            await event.send(
                MessageChain([Plain("first"), Location(lat=0, lon=0, title="place"), Plain("last")])
            )
        assert len(submissions) == 2
        assert adapter.state.message_status(raw["id"]) == "partial"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "changes",
    [
        {"coordinateSystem": "unknown"},
        {"latitude": True},
        {"longitude": 181},
        {"name": "x\ny"},
        {"name": "地" * 1366},
        {"address": "x\x00"},
    ],
)
async def test_invalid_location_not_delivered(serve, tmp_path, changes):
    raw = message(type=48, location=pin(**changes))
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    try:
        await adapter.process_native_event(native_event(raw))
        assert queue.empty()
    finally:
        await adapter.terminate()


async def test_location_quote_needs_real_mention_in_mention_mode(serve, tmp_path):
    raw = message(
        threadId="room@chatroom",
        body="@bot 提问",
        type=49,
        appMessageType=57,
        quote={"type": 48, "senderId": "bot", "serverId": "800", "state": "unsupported"},
    )
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, raw, enable_location=True, group_reply_mode="mention"
    )
    adapter.client.native_version = (4, 16, 0)
    try:
        await adapter.process_native_event(native_event(raw))
        assert queue.empty()
    finally:
        await adapter.terminate()


async def test_location_tool_rechecks_source_after_quote_lookup(serve, tmp_path):
    from aiohttp import web

    raw = message(
        type=49,
        appMessageType=57,
        quote=dict(type=1, senderId="user", serverId="899", state="embedded"),
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    posts = []
    original = message(id="m0", serverId="899")

    async def handler(req):
        if req.method == "POST":
            posts.append(req.path)
            return web.Response(status=403)
        if req.path.endswith("/messages"):
            return web.json_response({"items": [original]})
        if req.path.endswith("/m0"):
            raw["recall"] = {}
            return web.json_response(original)
        return web.json_response(raw)

    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        response = await plugin.wechat_send_location(event, "地点", 0, 0)
        assert not posts and not json.loads(response)["ok"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("deleted", [False, True])
async def test_location_rejects_conflicting_or_deleted_detail(serve, tmp_path, deleted):
    raw = message(type=48, location=pin(), deleted=deleted)
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    try:
        event = native_event(raw)
        if deleted:
            await adapter.process_native_event(event)
        else:
            event["data"]["serverId"] = "other"
            with pytest.raises(ValueError, match="message_identity_mismatch"):
                await adapter.process_native_event(event)
        assert queue.empty()
    finally:
        await adapter.terminate()
