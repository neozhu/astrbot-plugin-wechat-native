import json

import pytest
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.provider import ProviderRequest
from astrbot.core.agent.tool import ToolSet
from astrbot.core.provider.register import llm_tools
from conftest import module
from test_adapter import make_adapter, message, native_event

SONG_URL = "https://music.example/sunny"


async def test_user_supplied_song_page_sends_one_native_card(serve, tmp_path):
    raw = message(body=f"把《晴天》发成音乐卡片 {SONG_URL}")
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, raw, enable_music_cards=True)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        for _ in range(2):
            data = json.loads(
                await plugin.wechat_send_music_card(event, url=SONG_URL, title="晴天")
            )
            assert data["status"] == "accepted"
        assert [payload for _, payload in posts] == [
            {"kind": "music", "threadId": "peer", "title": "晴天", "url": SONG_URL}
        ]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("subtype", [3, 76])
async def test_incoming_music_card_exposes_bounded_song_metadata(serve, tmp_path, subtype):
    raw = message(
        type=49,
        appMessageType=subtype,
        body=None,
        link={
            "title": "晴天",
            "url": SONG_URL,
            "music": {
                "singer": "周杰伦",
                "album": "叶惠美",
                "dataUrl": "https://example.invalid/signed-audio",
            },
        },
    )
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_media=False)
    try:
        await adapter.process_native_event(native_event(raw))
        text = queue.get_nowait().message_str
        assert "晴天" in text and "周杰伦" in text and "叶惠美" in text
        assert "signed-audio" not in text
    finally:
        await adapter.terminate()


def music_request(plugin, *names):
    from dataclasses import replace

    return ProviderRequest(
        func_tool=ToolSet(
            [
                replace(llm_tools.get_func(name), handler_module_path=type(plugin).__module__)
                for name in names
            ]
        )
    )


async def test_song_name_without_user_link_does_not_send_music_card(serve, tmp_path):
    raw = message(body="点一首周杰伦的《晴天》")
    adapter, queue, _, posts = await make_adapter(
        serve,
        tmp_path,
        raw,
        enable_music_cards=True,
        enable_music_search=True,
        music_search_country="CN",
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        await plugin.scope_music_cards(event, music_request(plugin, "wechat_send_music_card"))
        assert not event.is_stopped()

        data = json.loads(await plugin.wechat_send_music_card(event, url=SONG_URL, title="晴天"))
        assert data["status"] == "invalid_request"
        assert not posts
    finally:
        await adapter.terminate()


async def test_music_card_uncertain_receipt_reuses_key_without_another_post(serve, tmp_path):
    from aiohttp import web

    raw = message(body=f"把《晴天》发成音乐卡片 {SONG_URL}")
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_music_cards=True)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    calls = []

    async def transport(req):
        if req.method == "POST":
            calls.append(("POST", req.headers["Idempotency-Key"]))
            assert (await req.json())["kind"] == "music"
            return web.json_response({}, status=503)
        assert req.path.endswith("/sends/by-idempotency-key")
        calls.append(("GET", req.query["key"]))
        return web.json_response({}, status=404)

    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(transport) + "/v1"
        for _ in range(2):
            data = json.loads(
                await plugin.wechat_send_music_card(event, url=SONG_URL, title="晴天")
            )
            assert data["status"] == "needs_review"
        assert [method for method, _ in calls] == ["POST", "GET", "GET"]
        assert len({key for _, key in calls}) == 1
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "mode,mentioned,prefix,wakes",
    [
        ("mention", False, "", False),
        ("mention", True, "", True),
        ("all", False, "", True),
        ("probability", False, "kafka", True),
        ("probability", False, "", False),
        ("disabled", True, "", False),
    ],
)
async def test_link_music_card_follows_group_modes(serve, tmp_path, mode, mentioned, prefix, wakes):
    from types import SimpleNamespace

    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.waking_check.stage import WakingCheckStage

    thread = "room@chatroom"
    raw = message(
        threadId=thread,
        body=("@机器人\u2005" if mentioned else "") + prefix + f"把《晴天》发成音乐卡片 {SONG_URL}",
        mentions={"state": "known", "self": mentioned},
    )
    adapter, queue, _, posts = await make_adapter(
        serve, tmp_path, raw, group_reply_mode=mode, enable_music_cards=True
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        await adapter.process_native_event(native_event(raw))
        if not queue.empty():
            event = queue.get_nowait()
            config = {"platform_settings": {}, "admins_id": [], "wake_prefix": ["kafka"]}
            manager = SimpleNamespace(context=SimpleNamespace(get_config=lambda umo: config))
            stage = WakingCheckStage()
            await stage.initialize(PipelineContext(config, manager, "default"))
            await stage.process(event)
            await plugin.scope_music_cards(event, music_request(plugin, "wechat_send_music_card"))
        expected = {"kind": "music", "threadId": thread, "title": "晴天", "url": SONG_URL}
        assert [payload for _, payload in posts] == ([expected] if wakes else [])
    finally:
        await adapter.terminate()


async def test_older_native_does_not_attempt_music_send(serve, tmp_path):
    from aiohttp import web

    raw = message(body=f"把《晴天》发成音乐卡片 {SONG_URL}")
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, raw, enable_music_cards=True)
    plugin = object.__new__(module("main").WeChatNativePlugin)

    async def native(req):
        assert req.method == "GET" and req.path.endswith("/status")
        return web.json_response({"version": {"version": "4.1.0"}})

    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        adapter.client.api_url = await serve(native) + "/v1"
        await adapter.client.status()
        data = json.loads(await plugin.wechat_send_music_card(event, url=SONG_URL, title="晴天"))
        assert data["status"] == "unsupported_version" and "v4.2.0" in data["message"]
    finally:
        await adapter.terminate()


def music_component(**fields):
    from astrbot.api.message_components import Music

    values = {
        "_type": "163",
        "url": SONG_URL,
        "audio": "https://cdn.example/sunny.mp3",
        "title": "晴天",
        "content": "周杰伦",
        "image": "https://cdn.example/sunny.jpg",
    }
    return Music(**{**values, **fields})


async def test_music_component_in_reply_chain_sends_native_card(serve, tmp_path):
    raw = message(body="点歌 晴天")
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, raw, enable_music_cards=True)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        await event.send(MessageChain([music_component()]))
        assert [payload for _, payload in posts] == [
            {
                "kind": "music",
                "threadId": "peer",
                "url": SONG_URL,
                "title": "晴天",
                "singer": "周杰伦",
                "dataUrl": "https://cdn.example/sunny.mp3",
                "coverUrl": "https://cdn.example/sunny.jpg",
            }
        ]
    finally:
        await adapter.terminate()


async def test_music_component_leaves_out_unusable_optional_addresses(serve, tmp_path):
    raw = message(body="点歌 晴天")
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, raw, enable_music_cards=True)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        component = music_component(
            url="", audio=SONG_URL, content="", image="http://10.0.0.1/cover.jpg"
        )
        await event.send(MessageChain([component]))
        assert [payload for _, payload in posts] == [
            {
                "kind": "music",
                "threadId": "peer",
                "url": SONG_URL,
                "title": "晴天",
                "dataUrl": SONG_URL,
            }
        ]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    ("options", "fields", "error"),
    [
        ({}, {}, "未启用微信音乐卡片发送"),
        ({"enable_music_cards": True}, {"title": " "}, "需要歌名"),
        ({"enable_music_cards": True}, {"url": "ftp://x", "audio": ""}, "需要歌名"),
    ],
)
async def test_music_component_rejects_whole_chain_before_sending(
    serve, tmp_path, options, fields, error
):
    raw = message(body="点歌 晴天")
    adapter, queue, _, posts = await make_adapter(serve, tmp_path, raw, **options)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        chain = MessageChain([Plain("为你点播"), music_component(**fields)])
        with pytest.raises(ValueError, match=error):
            await event.send(chain)
        assert posts == []
        assert adapter.state.message_status(raw["id"]) == "failed"
    finally:
        await adapter.terminate()
