import json

import pytest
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


def song(url=SONG_URL, album="叶惠美"):
    return {
        "kind": "song",
        "trackName": "晴天",
        "artistName": "周杰伦",
        "collectionName": album,
        "trackViewUrl": url,
    }


@pytest.mark.parametrize("thread", ["peer", "room@chatroom"])
async def test_unique_song_request_searches_and_sends_only_one_card(serve, tmp_path, thread):
    from unittest.mock import patch

    is_group = thread.endswith("@chatroom")
    raw = message(
        threadId=thread,
        body=("@机器人\u2005" if is_group else "") + "点一首周杰伦的《晴天》",
        mentions={"state": "known", "self": is_group},
    )
    adapter, queue, _, posts = await make_adapter(
        serve, tmp_path, raw, enable_music_cards=True, enable_music_search=True
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        req = music_request(plugin, "wechat_search_music", "wechat_send_music_card")
        with patch.object(
            module("music_tools"),
            "_search_apple",
            return_value=[song("https://music.apple.com/cn/song/example/111")],
        ) as catalog:
            await plugin.scope_music_cards(event, req)
        catalog.assert_awaited_once_with("CN", "晴天", "周杰伦")
        assert event.is_stopped() and event.get_result().chain == []
        assert [payload for _, payload in posts] == [
            {
                "kind": "music",
                "threadId": thread,
                "title": "晴天",
                "url": "https://music.apple.com/cn/song/example/111",
                "singer": "周杰伦",
                "album": "叶惠美",
            }
        ]
    finally:
        await adapter.terminate()


async def test_multiple_versions_wait_for_same_requester_to_choose(serve, tmp_path):
    from unittest.mock import patch

    raw = message(body="点一首周杰伦的《晴天》")
    adapter, queue, _, posts = await make_adapter(
        serve, tmp_path, raw, enable_music_cards=True, enable_music_search=True
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    current = raw

    async def detail(message_id):
        assert current["id"] == message_id
        return current

    try:
        adapter.client.message = detail
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        with patch.object(
            module("music_tools"),
            "_search_apple",
            return_value=[
                song("https://music.apple.com/cn/song/example/111"),
                song("https://music.apple.com/cn/song/example/222", "演唱会"),
            ],
        ):
            await plugin.scope_music_cards(
                event, music_request(plugin, "wechat_search_music", "wechat_send_music_card")
            )
        assert event.is_stopped()
        assert len(posts) == 1 and "选第1首" in posts[0][1]["text"]

        current = message(id="m2", serverId="901", senderId="somebody", body="选第2首")
        await adapter.process_native_event(native_event(current, "2"))
        other_event = queue.get_nowait()
        await plugin.scope_music_cards(
            other_event, music_request(plugin, "wechat_search_music", "wechat_send_music_card")
        )
        assert len(posts) == 2 and "候选已失效" in posts[-1][1]["text"]

        current = message(id="m3", serverId="902", body="选第2首")
        await adapter.process_native_event(native_event(current, "3"))
        choice_event = queue.get_nowait()
        await plugin.scope_music_cards(
            choice_event, music_request(plugin, "wechat_search_music", "wechat_send_music_card")
        )
        assert choice_event.is_stopped()
        assert len(posts) == 3 and posts[-1][1]["url"].endswith("/222")
    finally:
        await adapter.terminate()


async def test_unavailable_catalog_and_untrusted_url_make_no_music_post(serve, tmp_path):
    from unittest.mock import patch

    raw = message(body="点歌 晴天")
    adapter, queue, _, posts = await make_adapter(
        serve, tmp_path, raw, enable_music_cards=True, enable_music_search=True
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    try:
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        unsolicited = json.loads(
            await plugin.wechat_send_music_card(event, url=SONG_URL, title="晴天")
        )
        assert unsolicited["status"] == "invalid_request" and not posts
        error = module("tool_support").ToolError("not_available", "music_catalog_unavailable")
        with patch.object(module("music_tools"), "_search_apple", side_effect=error):
            await plugin.scope_music_cards(
                event, music_request(plugin, "wechat_search_music", "wechat_send_music_card")
            )
        assert len(posts) == 1 and "暂时无法访问曲库" in posts[0][1]["text"]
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


async def test_music_catalog_uses_song_query_without_native_credentials(
    serve, tmp_path, monkeypatch
):
    from aiohttp import web

    raw = message(body="搜一下周杰伦的晴天")
    adapter, queue, _, posts = await make_adapter(
        serve,
        tmp_path,
        raw,
        enable_music_cards=True,
        enable_music_search=True,
        music_search_country="tw",
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    queries = []

    async def apple(req):
        queries.append(dict(req.query))
        assert req.headers.get("Authorization") is None
        return web.json_response(
            {
                "results": [
                    song("https://music.apple.com/tw/song/example/111"),
                    song("https://unrelated.example/signed-track"),
                ]
            }
        )

    try:
        monkeypatch.setattr(module("music_tools"), "APPLE_SEARCH_URL", await serve(apple))
        await adapter.process_native_event(native_event(raw))
        event = queue.get_nowait()
        data = json.loads(await plugin.wechat_search_music(event, "晴天", "周杰伦"))
        assert data["count"] == 1 and data["items"][0]["exactMatch"] is True
        assert queries == [
            {
                "country": "TW",
                "media": "music",
                "entity": "song",
                "limit": "8",
                "term": "晴天 周杰伦",
            }
        ]
        assert not posts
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
