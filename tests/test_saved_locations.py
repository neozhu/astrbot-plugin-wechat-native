import json

from aiohttp import web
from conftest import module
from test_adapter import make_adapter, native_event
from test_connection_recovery import MemoryKV, robot
from test_connection_view import plugin
from test_own_profile import profile, profile_api


def place(**changes):
    return (
        dict(
            id="",
            name="总部",
            address="一号路",
            latitude=0,
            longitude=121.1,
            coordinateSystem="gcj02",
            tags=["公司", "办公室"],
            default=True,
            enabled=True,
        )
        | changes
    )


async def test_manage_locations(serve, monkeypatch):
    username = "bot"

    async def native(req):
        assert req.method == "GET"
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server", version="4.16.0"))
        return web.json_response(profile(username=username))

    instance, ctx = plugin([robot(await serve(native), enable_location=True)])
    kv = MemoryKV()
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx)

    async def read():
        return (await call())[1]["locations"]

    initial = await read()
    assert initial["items"] == []
    args = dict(revision=initial["revision"], item=place())
    assert (await call("save_location", username="visitor", **args))[0] == 403
    for invalid in (
        dict(latitude=True),
        dict(longitude=181),
        dict(tags=["x\ny"]),
        dict(enabled="yes"),
        dict(coordinateSystem="other"),
        dict(name=" "),
    ):
        assert (await call("save_location", revision=initial["revision"], item=place(**invalid)))[
            0
        ] == 400
    assert (await call("save_location", **args))[1]["ok"]
    assert (await call("save_location", **args))[0] == 409
    first = await read()
    saved = first["items"][0]
    assert saved["id"] and saved["tags"] == ["公司", "办公室"]
    await call("save_location", revision=first["revision"], item=place(name="门店"))
    both = await read()
    assert [row["default"] for row in both["items"]] == [False, True]
    username = "other"
    assert (await read())["items"] == []
    assert (await call("delete_location", revision=both["revision"], id=saved["id"]))[0] == 409
    username = "bot"
    await call("save_location", revision=both["revision"], item=dict(saved, name="新总部"))
    edited = await read()
    assert edited["items"][0]["name"] == "新总部"
    await call("delete_location", revision=edited["revision"], id=edited["items"][0]["id"])
    assert [row["name"] for row in (await read())["items"]] == ["门店"]


async def test_saved_location_tools(serve, tmp_path, monkeypatch):
    adapter, queue, raw, sent = await make_adapter(serve, tmp_path, enable_location=True)
    adapter.client.native_version = (4, 16, 0)
    adapter.state.bind_server("test-server")
    kv = MemoryKV()
    instance = object.__new__(module("main").WeChatNativePlugin)
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    panel = module("own_profile").ProfilePanel(kv)
    cfg = adapter.native_config

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="test-server", version="4.16.0"))
        return web.json_response(profile(username="bot"))

    async def save(item):
        args = dict(bot_id="native-a", action="read")
        current = (await panel.perform(adapter.client, cfg, None, args))["locations"]
        args.update(action="save_location", revision=current["revision"], item=item)
        await panel.perform(adapter.client, cfg, None, args)

    try:
        url = adapter.client.api_url
        adapter.client.api_url = await serve(native)
        await save(place(enabled=False, default=False, name="隐藏"))
        await save(place())
        adapter.client.api_url = url
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        listed = json.loads(await instance.wechat_list_saved_locations(event))
        (item,) = listed["items"]
        assert set(item) == {"id", "name", "tags", "default"}
        assert item["name"] == "总部" and item["default"]

        async def send(uid):
            return json.loads(await instance.wechat_send_saved_location(event, uid))

        assert not (await send("unknown"))["ok"]
        for _ in range(2):
            assert (await send(item["id"]))["status"] == "accepted"
        assert len(sent) == 1
        assert sent[0][1] == dict(
            kind="location",
            threadId="peer",
            name="总部",
            address="一号路",
            coordinateSystem="gcj02",
            latitude=0,
            longitude=121.1,
        )
        adapter.client.api_url = await serve(native)
        await save(place(id=item["id"], enabled=False))
        assert json.loads(await instance.wechat_list_saved_locations(event))["items"] == []
        assert not (await send(item["id"]))["ok"]
        assert len(sent) == 1
    finally:
        await adapter.terminate()
