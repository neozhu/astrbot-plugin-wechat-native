import asyncio
import json

import pytest
from aiohttp import web
from conftest import module
from test_adapter import message
from test_history_tools import tool_event


@pytest.mark.parametrize(
    "scenario",
    [
        "accepted",
        "lost",
        "full",
        "foreign",
        "denied",
        "unpin",
        "member",
        "stale",
        "invalid",
        "shutdown",
    ],
)
async def test_pins_scoped_and_deduplicated(serve, tmp_path, scenario):
    room = "room@chatroom"
    source = message(
        threadId=room,
        type=49,
        appMessageType=57,
        quote={"type": 1, "serverId": "910", "senderId": "other", "state": "embedded"},
    )
    token = tmp_path / "token"
    token.write_text("fake-admin")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        msg=source,
        enable_history_tools=True,
        enable_wechat_actions=True,
        group_reply_mode="all",
        admin_token_file=str(token),
        wechat_action_admins=[] if scenario == "denied" else ["user"],
    )
    adapter.client.native_version = (4, 16, 0)
    original = message(
        id="target",
        serverId="910",
        senderId="other",
        threadId="wrong" if scenario == "foreign" else room,
    )
    pin = dict(
        id=9,
        serverId="910",
        messageId="target",
        messageType=1,
        summary="通知",
        senderId="other",
        pinnedById="bot",
    )

    started = asyncio.Event()
    unpin = scenario in {"unpin", "stale"}
    pins = [pin] if unpin else []
    if scenario == "full":
        pins = [dict(pin, id=i, serverId=str(100 + i), messageId=str(i)) for i in range(5)]
    writes = []

    async def handler(req):
        if req.method != "GET":
            assert req.headers["Authorization"] == "Bearer fake-admin"
            writes.append(req.method)
            if req.method == "DELETE":
                assert req.path.endswith("/pins/9")
                return web.json_response(pins.pop())
            assert await req.json() == {"messageId": "target", "replaceEarliest": False}
            pins.append(pin)
            if scenario == "lost":
                return web.Response(status=503)
            return web.json_response(pin)
        if req.path.endswith("/pins"):
            if scenario == "shutdown":
                started.set()
                await asyncio.sleep(0.35)
            if scenario == "invalid":
                return web.json_response(
                    {"items": [{k: v for k, v in pin.items() if k != "messageId"}]}
                )
            return web.json_response({"items": pins})
        if req.path.endswith("/messages"):
            return web.json_response({"items": [original]})
        if req.path.endswith("/target"):
            return web.json_response(original)
        if req.path.endswith("/m1"):
            return web.json_response(source)
        return web.json_response(
            dict(
                id=room,
                roomId=room,
                accountId="a",
                ownerId="other" if scenario == "member" else "bot",
                isInGroup=True,
            )
        )

    adapter.admin_client.api_url = adapter.client.api_url = await serve(handler)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        if scenario == "shutdown":
            task = asyncio.create_task(plugin.wechat_list_group_pins(event))
            await asyncio.wait_for(started.wait(), 2)
            await adapter.terminate()
            assert task.cancelled()
            return
        data = json.loads(await plugin.wechat_list_group_pins(event))
        if scenario == "invalid":
            assert data["status"] == "not_available"
            return
        assert data["count"] == len(pins)
        if scenario == "stale":
            pins[0] = dict(pin, serverId="911", messageId="different")
        for _ in range(2):
            value = json.loads(
                await plugin.wechat_set_group_pin(event, not unpin, 9 if unpin else -1)
            )
            assert value["ok"] == (scenario in ("accepted", "lost", "unpin"))
        assert writes == (
            ["DELETE"]
            if scenario == "unpin"
            else ["POST"]
            if scenario in ("accepted", "lost")
            else []
        )
    finally:
        await adapter.terminate()
