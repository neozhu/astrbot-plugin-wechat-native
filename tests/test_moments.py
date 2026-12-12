import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from astrbot.api.provider import ProviderRequest
from astrbot.core.agent.tool import ToolSet
from astrbot.core.agent_wakeup import wake_main_agent
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.star_handler import star_handlers_registry
from conftest import module
from test_adapter import make_adapter, message
from test_history_tools import tool_event


def published():
    return {
        "id": "job-1",
        "accountId": "a",
        "kind": "moment_post",
        "state": "succeeded",
        "result": {"phase": "done", "remoteOutcome": "accepted", "momentId": "123"},
    }


def moment_tools():
    return ToolSet(
        [llm_tools.get_func("wechat_publish_moment"), llm_tools.get_func("wechat_delete_moment")]
    )


async def test_admin_chat_publishes_the_models_final_text(serve, tmp_path):
    raw = message(body="发朋友圈 说点你想告诉大家的事")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw)
    event.role = "admin"
    posts = []

    async def native(request):
        if request.method == "GET":
            assert request.path == "/accounts/a/messages/m1"
            return web.json_response(raw)
        assert request.method == "POST" and request.path == "/accounts/a/moments"
        posts.append(await request.json())
        return web.json_response(published(), status=202)

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        handlers = star_handlers_registry.get_handlers_by_module_name(type(plugin).__module__)
        assert {"post_moment", "delete_moment"}.isdisjoint(h.handler_name for h in handlers)
        tool = llm_tools.get_func("wechat_publish_moment")
        request = ProviderRequest(prompt=event.get_message_str(), func_tool=ToolSet([tool]))
        await plugin.scope_moment_tools(event, request)
        assert request.func_tool.get_tool(tool.name) is tool
        assert request.prompt == raw["body"]
        assert not posts

        text = "和大家分享一件小事：最近总算学会了给自己留一点慢下来的时间。"
        result = json.loads(await tool.handler(plugin, event, text=text))
        assert posts == [
            {"content": {"kind": "text", "text": text}, "visibility": {"kind": "everyone"}}
        ]
        assert result["status"] == "success"
        assert result["momentId"] == "123"
        assert not event.is_stopped()
        assert event.get_result() is None
    finally:
        await adapter.terminate()


def cron_event(
    adapter, *, job="allowed-job", source="cron", role="admin", session_id="a|private|peer"
):
    session = MessageSession(adapter.meta().id, MessageType.FRIEND_MESSAGE, session_id)
    return AgentWakeupEvent(
        context=SimpleNamespace(get_platform_inst=lambda _: adapter),
        session=session,
        platform_meta=adapter.meta(),
        prompt="整理资讯",
        source=source,
        source_id=job,
        role=role,
    )


async def test_scheduled_publish_uses_public_receipt_with_deduplication(serve, tmp_path):
    adapter, queue, _, _ = await make_adapter(serve, tmp_path, moments_cron_job_ids=["allowed-job"])
    adapter.state.bind_server("server-1")
    posts = []

    async def native(request):
        if request.path == "/status":
            return web.json_response({"serverId": "server-1", "version": "4.3.0"})
        if request.path == "/accounts/a":
            return web.json_response({"id": "a", "ownUsername": "bot", "authenticated": True})
        if request.method == "GET":
            return web.json_response(published())
        assert request.path == "/accounts/a/moments"
        posts.append((request.headers["Idempotency-Key"], await request.json()))
        return web.json_response(published(), status=202)

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        session = MessageSession(adapter.meta().id, MessageType.FRIEND_MESSAGE, "a|private|peer")
        await wake_main_agent(
            SimpleNamespace(get_platform_inst=lambda _: adapter, get_event_queue=lambda: queue),
            umo=str(session),
            user_prompt="整理资讯",
            source="cron",
            source_id="allowed-job",
            role="admin",
        )
        event = queue.get_nowait()
        tool = llm_tools.get_func("wechat_publish_moment")
        delete_tool = llm_tools.get_func("wechat_delete_moment")
        request = ProviderRequest(func_tool=ToolSet([tool, delete_tool]))
        await plugin.scope_moment_tools(event, request)
        assert request.func_tool.get_tool("wechat_publish_moment") is tool
        assert request.func_tool.get_tool("wechat_delete_moment") is None
        assert json.loads(await plugin.wechat_delete_moment(event, "123"))["status"] == (
            "permission_denied"
        )
        assert json.loads(await plugin.wechat_publish_moment(event, "", True))["status"] == (
            "invalid_request"
        )

        for wakeup, text in (
            (event, "开源动态"),
            (event, "本次运行再次尝试发布"),
            (cron_event(adapter), "开源动态"),
        ):
            result = json.loads(await plugin.wechat_publish_moment(wakeup, text))
            assert result["status"] == "success"
            assert result["action"] == "wechat_publish_moment"
            assert result["momentId"] == "123"
        assert len(posts) == 1
        assert adapter.state.action_intent_by_key(posts[0][0])["action"] == "publish_moment"
        assert posts[0][1] == {
            "content": {"kind": "text", "text": "开源动态"},
            "visibility": {"kind": "everyone"},
        }
        assert json.loads(await plugin.wechat_publish_moment(cron_event(adapter), "下一期"))["ok"]
        assert len(posts) == 2
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "overrides",
    [
        {"job": "another-job"},
        {"source": "plugin"},
        {"role": "member"},
        {"session_id": "b|private|peer"},
        {"session_id": "a|group|team%40chatroom"},
    ],
)
async def test_scheduled_moment_denies_other_events(serve, tmp_path, overrides):
    adapter, _, _, _ = await make_adapter(serve, tmp_path, moments_cron_job_ids=["allowed-job"])
    adapter.state.bind_server("server-1")

    async def forbidden(*args, **kwargs):
        pytest.fail("untrusted input must not reach Native")

    try:
        adapter.client._request = forbidden
        plugin = object.__new__(module("main").WeChatNativePlugin)
        event = cron_event(adapter, **overrides)
        request = ProviderRequest(func_tool=moment_tools())
        await plugin.scope_moment_tools(event, request)
        assert request.func_tool is None
        outcome = json.loads(await plugin.wechat_publish_moment(event, "正文"))
        assert outcome["status"] == "permission_denied"
    finally:
        await adapter.terminate()


async def test_tool_filters_preserve_other_tools_in_order(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, msg=message())
    event.role = "member"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        names = [
            "wechat_get_recent_messages",
            "wechat_publish_moment",
            "wechat_save_favorite_note",
            "wechat_search_messages",
        ]
        original = ToolSet([llm_tools.get_func(name) for name in names])
        request = ProviderRequest(func_tool=original)
        await plugin.scope_favorite_note_tools(event, request)
        await plugin.scope_moment_tools(event, request)
        assert [tool.name for tool in request.func_tool.tools] == [names[0], names[-1]]
        assert [tool.name for tool in original.tools] == names
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("thread, role", [("peer", "member"), ("room@chatroom", "admin")])
async def test_moment_tools_require_an_admin_private_chat(serve, tmp_path, thread, role):
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=message(threadId=thread), group_reply_mode="all"
    )
    event.role = role

    async def forbidden(*args, **kwargs):
        pytest.fail("unauthorized chat must not reach Native")

    try:
        adapter.client._request = forbidden
        plugin = object.__new__(module("main").WeChatNativePlugin)
        request = ProviderRequest(func_tool=moment_tools())
        await plugin.scope_moment_tools(event, request)
        assert request.func_tool is None
        posted = json.loads(await plugin.wechat_publish_moment(event, "正文"))
        deleted = json.loads(await plugin.wechat_delete_moment(event, "123"))
        assert posted["status"] == deleted["status"] == "permission_denied"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("changes", [{"serverId": "foreign"}, {"version": "4.2.0"}])
async def test_scheduled_moment_checks_bound_native_server(serve, tmp_path, changes):
    adapter, _, _, _ = await make_adapter(serve, tmp_path, moments_cron_job_ids=["allowed-job"])
    adapter.state.bind_server("server-1")
    calls = []

    async def native(request):
        calls.append((request.method, request.path))
        if request.path == "/status":
            return web.json_response({"serverId": "server-1", "version": "4.3.0", **changes})
        return web.json_response({"id": "a", "ownUsername": "bot", "authenticated": True})

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        outcome = json.loads(await plugin.wechat_publish_moment(cron_event(adapter), "正文"))
        assert outcome["status"] == "not_available"
        assert calls == [("GET", "/accounts/a"), ("GET", "/status")]
    finally:
        await adapter.terminate()


async def test_scheduled_moment_requires_restarting_old_client(serve, tmp_path, monkeypatch):
    adapter, _, _, _ = await make_adapter(serve, tmp_path, moments_cron_job_ids=["allowed-job"])
    adapter.state.bind_server("server-1")
    monkeypatch.delattr(type(adapter.client), "post_moment")

    async def forbidden(*args, **kwargs):
        pytest.fail("the old client must not make a Moments request")

    monkeypatch.setattr(adapter.client, "_request", forbidden)
    try:
        event = cron_event(adapter)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        outcome = json.loads(await plugin.wechat_publish_moment(event, "正文"))
        assert outcome["status"] == "not_available"
        assert "重启 AstrBot" in outcome["message"]
        assert adapter.state.pending_actions("a") == []
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "source",
    [
        "legacy_card",
        "native_link",
        "native_article",
        "invalid_url",
        "subtype_mismatch",
        "news",
        "rewrite",
        "recalled",
        "foreign",
        "recalled_request",
    ],
)
async def test_publish_moment_checks_quoted_source(serve, tmp_path, source):
    url = {
        "native_article": "https://mp.weixin.qq.com/s/example",
        "invalid_url": "https://user:password@example.com/news",
    }.get(source, "https://example.com/news")
    card = message(
        id="original",
        serverId="903",
        type=49,
        appMessageType=5,
        link={"title": "今日新闻", "description": "新闻摘要", "url": url, "sourceName": "新闻号"},
    )
    original = (
        message(
            id="original",
            serverId="903",
            type=1,
            senderId="bot",
            direction="outgoing",
            body="当天新闻查询结果\n含来源",
        )
        if source == "news"
        else card
    )
    raw = message(
        body="帮我把引用的内容发到朋友圈",
        type=49,
        appMessageType=57,
        quote={
            "state": "embedded",
            "serverId": original["serverId"],
            "senderId": original["senderId"],
            "type": original["type"],
            "appMessageType": 4 if source == "subtype_mismatch" else original.get("appMessageType"),
            "embeddedLink": {"title": "嵌入标题", "url": "https://example.org/embedded"},
        },
    )
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw)
    event.role = "admin"
    calls = []

    async def native(request):
        if request.path == "/status":
            version = "4.3.0" if source == "legacy_card" else "4.4.0"
            return web.json_response({"serverId": "server-1", "version": version})
        if request.method == "GET":
            if request.path.endswith("/account-operations/job-1"):
                return web.json_response(published())
            if request.path.endswith("/messages/m1"):
                current = dict(raw, deleted=True) if source == "recalled_request" else raw
                return web.json_response(current)
            if request.path.endswith("/messages/original"):
                if source == "foreign":
                    return web.json_response(dict(original, accountId="foreign"))
                return web.json_response(original)
            assert request.path.endswith("/threads/peer/messages")
            return web.json_response({"items": [original]})
        assert request.path.endswith("/moments")
        assert request.headers["Idempotency-Key"]
        calls.append(await request.json())
        job = dict(published(), state="queued", result={"phase": "pending"})
        return web.json_response(job, status=202)

    try:
        adapter.client.api_url = await serve(native)
        await adapter.client.status()
        plugin = object.__new__(module("main").WeChatNativePlugin)
        if source == "recalled":
            adapter.state.recall(raw["threadId"], original["serverId"], original["id"])
        rewrite = source == "rewrite"
        text = {"rewrite": "改写后的动态", "native_link": "值得一读。"}.get(source, "")
        reply = await plugin.wechat_publish_moment(event, text, include_quote=not rewrite)
        outcome = json.loads(reply)
        if source in {"recalled", "foreign", "recalled_request", "invalid_url", "subtype_mismatch"}:
            assert outcome["ok"] is False
            assert not calls
            assert adapter.state.action_intent("a", "peer", "m1") is None
        else:
            assert outcome["momentId"] == "123"
            assert len(calls) == 1
            post = calls[0]
            assert post["visibility"] == {"kind": "everyone"}
            if source == "native_link":
                assert post["content"] == {
                    "kind": "link",
                    "title": "今日新闻",
                    "url": url,
                    "text": "值得一读。",
                }
                again = await plugin.wechat_publish_moment(event, text, include_quote=True)
                assert json.loads(again)["momentId"] == "123"
                assert len(calls) == 1
                return
            if source == "native_article":
                assert post["content"] == {
                    "kind": "article",
                    "title": "今日新闻",
                    "url": url,
                    "text": "",
                    "accountName": "新闻号",
                }
                return
            assert post["content"]["kind"] == "text"
            text = post["content"]["text"]
            if rewrite:
                assert text == "改写后的动态"
            elif source == "news":
                assert text == original["body"]
            else:
                assert all(
                    part in text for part in ("今日新闻", "新闻摘要", "https://example.com/news")
                )
    finally:
        await adapter.terminate()


async def test_publish_unknown_result_keeps_original_intent(serve, tmp_path):
    raw = message(body="请帮我公开发到朋友圈")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw)
    event.role = "admin"
    writes = []

    async def native(request):
        if request.method == "GET":
            assert request.path.endswith("/messages/m1")
            return web.json_response(raw)
        assert request.path.endswith("/moments")
        assert request.method == "POST"
        writes.append(request.headers["Idempotency-Key"])
        return web.json_response({}, status=504)

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for _ in range(2):
            outcome = json.loads(await plugin.wechat_publish_moment(event, "正文"))
            assert outcome["status"] == "needs_review"
        assert len(writes) == 1
        row = adapter.state.action_intent("a", "peer", "m1")
        assert row["status"] == "needs_review"
        assert row["key"] == writes[0]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "handler, argument, method",
    [
        ("wechat_publish_moment", "测试", "post_moment"),
        ("wechat_delete_moment", "123", "delete_moment"),
    ],
)
async def test_chat_moment_requires_restarting_old_client(
    serve, tmp_path, monkeypatch, handler, argument, method
):
    adapter, event, _ = await tool_event(serve, tmp_path)
    event.role = "admin"
    monkeypatch.delattr(type(adapter.client), method)

    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        outcome = json.loads(await getattr(plugin, handler)(event, argument))
        assert outcome["status"] == "not_available"
        assert "重启 AstrBot" in outcome["message"]
        assert adapter.state.action_intent("a", "peer", "m1") is None
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("status", [200, 504])
async def test_delete_moment_validates_receipt_and_never_repeats(serve, tmp_path, status):
    raw = message(body="请把 ID 为 123 的那条朋友圈删掉")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw)
    event.role = "admin"
    calls = []

    async def native(request):
        if request.method == "GET":
            assert request.path.endswith("/messages/m1")
            return web.json_response(raw)
        assert request.path.endswith("/moments/123")
        assert request.method == "DELETE"
        assert "Idempotency-Key" not in request.headers
        calls.append(request.path)
        return web.json_response({"id": "123", "profileError": None}, status=status)

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        tool = llm_tools.get_func("wechat_delete_moment")
        request = ProviderRequest(func_tool=ToolSet([tool]))
        await plugin.scope_moment_tools(event, request)
        assert request.func_tool.get_tool(tool.name) is tool
        assert json.loads(await tool.handler(plugin, event, moment_id=123))["status"] == (
            "invalid_request"
        )
        first = json.loads(await tool.handler(plugin, event, moment_id="123"))
        second = json.loads(await tool.handler(plugin, event, moment_id="123"))
        other = json.loads(await tool.handler(plugin, event, moment_id="456"))
        assert first["status"] == ("success" if status == 200 else "needs_review")
        assert first.get("momentId") == ("123" if status == 200 else None)
        assert first == second
        assert other["status"] == "needs_review"
        assert len(calls) == 1
        assert not event.is_stopped()
    finally:
        await adapter.terminate()
