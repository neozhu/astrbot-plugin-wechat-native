import json

import pytest
from aiohttp import web
from conftest import module
from test_adapter import make_adapter, message, native_event
from test_history_tools import tool_event

ARTICLE_URL = "http://mp.weixin.qq.com/s?__biz=private-original"


def article_card(**changes):
    return message(
        **{
            "id": "article-1",
            "serverId": "901",
            "type": 49,
            "appMessageType": 5,
            "body": None,
            "link": {"title": "原卡片标题", "url": ARTICLE_URL},
            **changes,
        }
    )


def article_contents(**changes):
    return {
        "url": ARTICLE_URL,
        "title": "公众号原文标题",
        "author": "作者",
        "accountName": "示例公众号",
        "publishedAt": "2026-03-04T12:30:00+08:00",
        "markdown": "# 小标题\n\n第一段。\n\n第二段。",
        **changes,
    }


@pytest.mark.parametrize(
    "case", ["second", "cover_returned", "changed", "missing", "legacy", "removed", "shortened"]
)
async def test_secondary_article_checks_selected_link_before_and_after_read(serve, tmp_path, case):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    adapter.client.native_version = (4, 16, 0) if case == "legacy" else (4, 17, 0)
    second = "https://mp.weixin.qq.com/s/private-second"
    calls = []

    async def native(request):
        calls.append(dict(request.query))
        if request.path.endswith("/article"):
            url = ARTICLE_URL if case == "cover_returned" else second
            return web.json_response(article_contents(url=url, markdown="第二篇正文"))
        entries = [{"index": 0, "articleReadable": True, "url": ARTICLE_URL}]
        if case == "removed" and len(calls) == 3:
            return web.json_response(article_card())
        if case != "missing" and not (case == "shortened" and len(calls) == 3):
            url = ARTICLE_URL if case == "changed" and len(calls) == 3 else second
            entries.append({"index": 1, "articleReadable": True, "url": url})
        return web.json_response(
            article_card(summary={"kind": "official_account_articles", "items": entries})
        )

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = await plugin.wechat_read_article(event, "article-1", item=1)
        data = json.loads(output)
        assert second not in output and ARTICLE_URL not in output
        if case == "legacy":
            assert not calls and data["status"] == "article_item_unsupported"
        elif case == "missing":
            assert calls == [{}] and data["status"] == "article_item_not_found"
        else:
            assert calls == [{}, {"item": "1"}, {}]
            if case == "second":
                assert data["item"] == 1 and data["markdown"] == "第二篇正文"
            else:
                assert data["status"] == "article_source_unavailable" and "markdown" not in data
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("item", [-1, True, "1", 2**32])
async def test_article_invalid_index_is_rejected(serve, tmp_path, item):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = await plugin.wechat_read_article(event, "article-1", item=item)
        assert json.loads(output)["status"] == "invalid_request"
    finally:
        await adapter.terminate()


async def test_article_reads_current_chat_history_message_by_id(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    calls = []

    async def native(request):
        calls.append(request.path)
        assert request.method == "GET" and not request.query
        assert request.headers["Authorization"] == "Bearer fake"
        if request.path == "/accounts/a/messages/article-1":
            return web.json_response(article_card())
        assert request.path == "/accounts/a/messages/article-1/article"
        return web.json_response(article_contents())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_read_article(event, "article-1"))
        assert output["ok"]
        assert {k: output[k] for k in article_contents() if k != "url"} == {
            k: v for k, v in article_contents().items() if k != "url"
        }
        assert output["messageId"] == "article-1"
        assert not output["truncated"]
        assert "url" not in output
        assert calls == [
            "/accounts/a/messages/article-1",
            "/accounts/a/messages/article-1/article",
            "/accounts/a/messages/article-1",
        ]
    finally:
        await adapter.terminate()


def quoted_question(card=None, **changes):
    card = card or article_card()
    return message(
        **{
            "threadId": card["threadId"],
            "type": 49,
            "appMessageType": 57,
            "body": "总结这篇文章",
            "quote": {
                "type": 49,
                "appMessageType": 5,
                "state": "embedded",
                "serverId": card["serverId"],
                "senderId": card["senderId"],
                "embeddedLink": {"url": "https://unrelated.invalid/quoted-link"},
            },
            **changes,
        }
    )


@pytest.mark.parametrize(
    "source_seen,sender_matches,item",
    [(True, True, 0), (False, True, 0), (True, False, 0), (True, True, 1)],
)
async def test_article_quote_uses_verified_original(
    serve, tmp_path, source_seen, sender_matches, item
):
    original = article_card()
    second = "https://mp.weixin.qq.com/s/second"
    if item:
        original["summary"] = {
            "kind": "official_account_articles",
            "items": [
                {"index": 0, "articleReadable": True, "url": ARTICLE_URL},
                {"index": 1, "articleReadable": True, "url": second},
            ],
        }
    quoted = original if sender_matches else dict(original, senderId="different-sender")
    question = quoted_question(quoted, body="总结第二篇文章" if item else "总结这篇文章")
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, enable_history_tools=True, enable_media=False
    )
    article_requests = []

    async def native(request):
        if request.path.endswith("/messages/article-1"):
            return web.json_response(original)
        if request.path.endswith("/messages/m1"):
            return web.json_response(question)
        assert request.path.endswith("/messages/article-1/article")
        article_requests.append(dict(request.query))
        return web.json_response(article_contents(url=second if item else ARTICLE_URL))

    adapter.client.api_url = await serve(native)
    adapter.client.native_version = (4, 17, 0)
    try:
        if source_seen:
            await adapter.process_native_event(native_event(original))
            queue.get_nowait()
        await adapter.process_native_event(native_event(question, cursor="2"))
        event = queue.get_nowait()
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_read_article(event, item=item))
        if source_seen and sender_matches:
            assert output["messageId"] == "article-1"
            assert article_requests == [{"item": "1"} if item else {}]
        else:
            assert output["status"] == "article_source_unavailable"
            assert not article_requests
    finally:
        await adapter.terminate()


def article_request():
    from astrbot.core.provider.entities import ProviderRequest, ToolSet
    from astrbot.core.provider.register import llm_tools

    return ProviderRequest(func_tool=ToolSet([llm_tools.get_func("wechat_read_article")]))


async def test_article_card_share_displays_card_only(serve, tmp_path):
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=article_card(), enable_history_tools=True, enable_media=False
    )

    async def native(request):
        pytest.fail("a bare article card must not trigger an article lookup")

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        assert event.message_str.startswith("[链接卡片] 原卡片标题")
        request = article_request()
        await plugin.scope_article_tool(event, request)
        assert request.func_tool is None
        output = json.loads(await plugin.wechat_read_article(event, "article-1"))
        assert output["status"] == "permission_denied"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "mode,mentioned,body,whitelisted,expected",
    [
        ("mention", True, "总结这篇文章", True, True),
        ("mention", False, "@机器人 总结这篇文章", True, False),
        ("all", False, "总结这篇文章", True, True),
        ("probability", False, "机器人 总结这篇文章", True, True),
        ("probability", True, "总结这篇文章", True, True),
        ("probability", False, "总结这篇文章", True, False),
        ("disabled", True, "机器人 总结这篇文章", True, False),
        ("all", True, "机器人 总结这篇文章", False, False),
    ],
)
async def test_article_group_question_uses_normal_astrbot_wake_rules(
    serve, tmp_path, mode, mentioned, body, whitelisted, expected
):
    from types import SimpleNamespace

    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.waking_check.stage import WakingCheckStage

    original = article_card(threadId="room@chatroom")
    question = quoted_question(original, body=body, mentions={"state": "known", "self": mentioned})
    adapter, queue, _, _ = await make_adapter(
        serve,
        tmp_path,
        enable_history_tools=True,
        enable_media=False,
        group_reply_mode=mode,
        allowed_groups=["room@chatroom" if whitelisted else "other@chatroom"],
    )
    reads = []

    async def native(request):
        if request.path.endswith("/messages/article-1"):
            return web.json_response(original)
        if request.path.endswith("/messages/m1"):
            return web.json_response(question)
        assert request.path.endswith("/messages/article-1/article")
        reads.append(request.path)
        return web.json_response(article_contents())

    adapter.client.api_url = await serve(native)
    try:
        await adapter.process_native_event(native_event(original))
        if not queue.empty():
            queue.get_nowait()
        await adapter.process_native_event(native_event(question, cursor="2"))
        if not queue.empty():
            event = queue.get_nowait()
            config = {"platform_settings": {}, "admins_id": [], "wake_prefix": ["机器人"]}
            manager = SimpleNamespace(context=SimpleNamespace(get_config=lambda umo: config))
            stage = WakingCheckStage()
            await stage.initialize(PipelineContext(config, manager, "default"))
            await stage.process(event)
            plugin = object.__new__(module("main").WeChatNativePlugin)
            request = article_request()
            await plugin.scope_article_tool(event, request)
            assert bool(request.func_tool) is expected
            output = json.loads(await plugin.wechat_read_article(event))
            assert output["ok"] is expected
        assert bool(reads) is expected
    finally:
        await adapter.terminate()


async def test_article_body_keeps_readable_markdown_and_omits_addresses(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)

    async def native(request):
        if request.path.endswith("/article"):
            return web.json_response(
                article_contents(
                    title="标题 https://private.test/title",
                    markdown=(
                        "# 段落\n\n"
                        "参见 [**第一份报告**](https://private.test/ref?ticket=secret)。\n\n"
                        "![图表说明](https://private.test/chart.png)\n\n"
                        "![](https://private.test/empty.png)\n\n"
                        "更多https://private.test/plain，后续。\n\n"
                        "| 年份 | 说明 |\n| --- | --- |\n| 2026 | www.private.test |"
                    ),
                )
            )
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        encoded = await plugin.wechat_read_article(event, "article-1")
        output = json.loads(encoded)
        assert output["ok"]
        assert output["title"].startswith("标题")
        assert output["markdown"].startswith("# 段落\n\n参见 **第一份报告**。")
        assert "图表说明" in output["markdown"]
        assert "更多，后续。" in output["markdown"]
        assert "| 年份 | 说明 |" in output["markdown"]
        assert all(secret not in encoded for secret in ("http", "www.", "private", "ticket", "![]"))
    finally:
        await adapter.terminate()


async def test_article_result_budget_checks_json_bytes_and_keeps_partial_text(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    markdown = '# 标题\n\n' + '很长的一段话「\\ \"引用\"」\n' * 2000

    async def native(request):
        if request.path.endswith("/article"):
            return web.json_response(article_contents(markdown=markdown))
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        encoded = await plugin.wechat_read_article(event, "article-1")
        output = json.loads(encoded)
        assert output["ok"] and output["truncated"]
        assert len(encoded.encode("utf-8")) <= 16 * 1024
        assert output["markdown"].startswith("# 标题\n\n很长的一段话")
        assert markdown.startswith(output["markdown"])
        assert output["title"] == "公众号原文标题"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "version,http_status,code,expected,should_request",
    [
        ((4, 1, 0), 404, "not_found", "article_unsupported_version", False),
        (None, 404, "not_found", "article_unavailable", True),
        ((4, 2, 0), 404, "message_not_found", "article_source_unavailable", True),
        ((4, 2, 0), 409, "article_link_required", "article_link_required", True),
        ((4, 2, 0), 502, "article_unavailable", "article_unavailable", True),
        ((4, 15, 0), 502, "article_blocked", "article_blocked", True),
        ((4, 2, 0), 502, "article_upstream_rejected", "article_upstream_rejected", True),
        ((4, 2, 0), 403, "insufficient_scope", "configuration_error", True),
        ((4, 2, 0), 410, "message_recalled", "article_source_unavailable", True),
    ],
)
async def test_article_version_and_native_failures_are_distinguished(
    serve, tmp_path, version, http_status, code, expected, should_request
):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    adapter.client.native_version = version
    reads = []

    async def native(request):
        reads.append(request.path)
        if request.path.endswith("/article"):
            return web.json_response(
                {"error": {"code": code, "message": "secret page grant"}}, status=http_status
            )
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        encoded = await plugin.wechat_read_article(event, "article-1")
        assert json.loads(encoded)["status"] == expected
        assert "secret page grant" not in encoded
        assert bool(reads) is should_request
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "size,expected", [(1100 * 1024, "success"), (2 * 1024**2, "article_response_too_large")]
)
async def test_article_uses_native_single_message_json_limit(serve, tmp_path, size, expected):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)

    async def native(request):
        if request.path.endswith("/article"):
            return web.json_response(article_contents(markdown="字\n" + "a" * size))
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_read_article(event, "article-1"))
        assert output["status"] == expected
        if output["ok"]:
            assert output["truncated"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"accountId": "foreign"}, "article_source_unavailable"),
        ({"threadId": "another-chat"}, "article_source_unavailable"),
        ({"id": "another-message"}, "article_source_unavailable"),
        ({"recall": {"state": "recalled"}}, "article_source_unavailable"),
        ({"link": {"url": "https://example.invalid/s"}}, "article_link_required"),
        ({"link": {"url": "https://mp.weixin.qq.com.evil.invalid/s"}}, "article_link_required"),
        ({"link": {"url": "https://mp.weixin.qq.com@evil.invalid/s"}}, "article_link_required"),
        ({"link": {"url": "https://mp.weixin.qq.com:9999/s"}}, "article_link_required"),
        ({"type": 1}, "article_link_required"),
        ({"appMessageType": 57}, "article_link_required"),
    ],
)
async def test_article_rejects_mismatched_message_and_non_article_link(
    serve, tmp_path, changes, expected
):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    calls = []

    async def native(request):
        calls.append(request.path)
        return web.json_response(article_card(**changes))

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        invalid = json.loads(await plugin.wechat_read_article(event, ARTICLE_URL))
        assert invalid["status"] == "invalid_request" and not calls
        output = json.loads(await plugin.wechat_read_article(event, "article-1"))
        assert output["status"] == expected
        assert calls == ["/accounts/a/messages/article-1"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("change", ["recall", "stop", "sender", "removed_link"])
async def test_article_rechecks_source_and_event_before_releasing_body(serve, tmp_path, change):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    card = article_card()

    async def native(request):
        if request.path.endswith("/article"):
            if change == "recall":
                await adapter.process_native_event(
                    {
                        "cursor": "2",
                        "kind": "message.recalled",
                        "data": {"messageId": "article-1", "threadId": "peer", "serverId": "901"},
                    }
                )
            elif change == "stop":
                event.stop_event()
            elif change == "removed_link":
                card.pop("link")
            else:
                card["senderId"] = "replacement-sender"
            return web.json_response(article_contents())
        return web.json_response(card)

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        encoded = await plugin.wechat_read_article(event, "article-1")
        expected = "permission_denied" if change == "stop" else "article_source_unavailable"
        assert json.loads(encoded)["status"] == expected
        assert "第一段" not in encoded and "markdown" not in encoded
    finally:
        await adapter.terminate()


async def test_article_without_readable_body_returns_safe_feedback(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)

    async def native(request):
        if request.path.endswith("/article"):
            return web.json_response(article_contents(markdown="![](https://private.test/img)"))
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_read_article(event, "article-1"))
        assert output["status"] == "article_unavailable"
        assert "markdown" not in output
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("markdown,copies", [("", 1), ("正文", 1), ("", 34)])
async def test_article_media_summary(serve, tmp_path, markdown, copies):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)
    media = [
        {"kind": "image", "sourceKind": "direct"},
        {"kind": "video", "sourceKind": "player"},
        {"kind": "audio", "sourceKind": "reference"},
    ]

    async def native(request):
        if request.path.endswith("/article"):
            rows = [dict(item, mediaId="secret", url=ARTICLE_URL) for item in media * copies]
            return web.json_response(article_contents(markdown=markdown, media=rows))
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        encoded = await plugin.wechat_read_article(event, "article-1")
        output = json.loads(encoded)
        assert output["ok"] and output["markdown"] == markdown
        assert output["media"] == (media * copies)[:100]
        assert output["mediaCount"] == 3 * copies
        assert output["truncated"] is (copies == 34)
        assert "secret" not in encoded and ARTICLE_URL not in encoded
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("reason", ["timeout", "http_status", "authorization_invalid", "secret"])
async def test_article_safe_failure_reason(serve, tmp_path, reason):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_history_tools=True)

    async def native(request):
        if request.path.endswith("/article"):
            error = {
                "code": "article_unavailable",
                "reason": reason,
                "upstreamStatus": 403,
                "message": "secret",
            }
            return web.json_response({"error": error}, status=502)
        return web.json_response(article_card())

    adapter.client.api_url = await serve(native)
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        encoded = await plugin.wechat_read_article(event, "article-1")
        output = json.loads(encoded)
        assert output["status"] == "article_unavailable"
        assert "secret" not in encoded
        assert output.get("reason") == (None if reason == "secret" else reason)
        assert output.get("upstreamStatus") == (403 if reason == "http_status" else None)
    finally:
        await adapter.terminate()
