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


@pytest.mark.parametrize(
    "handler, usage",
    [("post_moment", "/发朋友圈 正文"), ("delete_moment", "/删朋友圈 <朋友圈 ID>")],
)
def test_moment_command_describes_usage_in_astrbot_registry(handler, usage):
    plugin = module("main").WeChatNativePlugin
    metadata = star_handlers_registry.get_handler_by_full_name(f"{plugin.__module__}_{handler}")
    assert "管理员私聊" in metadata.desc
    assert usage in metadata.desc


def published():
    return {
        "id": "job-1",
        "accountId": "a",
        "kind": "moment_post",
        "state": "succeeded",
        "result": {"phase": "done", "remoteOutcome": "accepted", "momentId": "123"},
    }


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
        assert set(tool.parameters["properties"]) == {"text"}
        request = ProviderRequest(func_tool=ToolSet([tool]))
        await plugin.scope_scheduled_moment_tool(event, request)
        assert request.func_tool.get_tool("wechat_publish_moment") is tool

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
    adapter, chat, _ = await tool_event(serve, tmp_path, moments_cron_job_ids=["allowed-job"])
    adapter.state.bind_server("server-1")
    chat.role = "admin"

    async def forbidden(*args, **kwargs):
        pytest.fail("untrusted input must not reach Native")

    try:
        adapter.client._request = forbidden
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for event in (chat, cron_event(adapter, **overrides)):
            req = ProviderRequest(func_tool=ToolSet([llm_tools.get_func("wechat_publish_moment")]))
            await plugin.scope_scheduled_moment_tool(event, req)
            assert req.func_tool is None
            result = json.loads(await plugin.wechat_publish_moment(event, "正文"))
            assert result["status"] == "permission_denied"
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
    "source", ["direct", "legacy_public", "private", "card", "news", "recalled", "foreign"]
)
async def test_publish_moment_from_admin_command(serve, tmp_path, source):
    card = message(
        id="original",
        serverId="903",
        type=49,
        appMessageType=5,
        link={"title": "今日新闻", "description": "新闻摘要", "url": "https://example.com/news"},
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
    raw = message(body="发朋友圈 新消息")
    if source == "legacy_public":
        raw["body"] = "发朋友圈 公开 新消息"
    elif source == "private":
        raw["body"] = "发朋友圈 仅自己 新消息"
    elif source != "direct":
        raw.update(
            body="发朋友圈",
            type=49,
            appMessageType=57,
            quote={
                "state": "embedded",
                "serverId": original["serverId"],
                "senderId": original["senderId"],
                "type": original["type"],
            },
        )
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw)
    calls = []

    async def native(request):
        if request.method == "GET":
            if request.path.endswith("/account-operations/job-1"):
                return web.json_response(published())
            if request.path.endswith("/messages/m1"):
                return web.json_response(raw)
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
        plugin = object.__new__(module("main").WeChatNativePlugin)
        if source == "recalled":
            adapter.state.recall(raw["threadId"], original["serverId"], original["id"])
        response = [item async for item in plugin.post_moment(event)]
        assert "管理员" in response[0].chain[0].text
        assert not calls
        event.continue_event()
        event.role = "admin"
        response = [item async for item in plugin.post_moment(event)]
        if source == "private":
            assert "仅自己" in response[0].chain[0].text
            assert not calls
        elif source in {"recalled", "foreign"}:
            assert "引用" in response[0].chain[0].text
            assert not calls
        else:
            assert "123" in response[0].chain[0].text
            assert len(calls) == 1
            post = calls[0]
            assert post["visibility"] == {"kind": "everyone"}
            assert post["content"]["kind"] == "text"
            text = post["content"]["text"]
            if source in {"direct", "legacy_public"}:
                assert text == "新消息"
            elif source == "news":
                assert text == original["body"]
            else:
                assert all(
                    part in text for part in ("今日新闻", "新闻摘要", "https://example.com/news")
                )
    finally:
        await adapter.terminate()


async def test_publish_unknown_result_keeps_original_intent(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, msg=message(body="发朋友圈 公开 正文"))
    event.role = "admin"
    writes = []

    async def native(request):
        assert request.path.endswith("/moments")
        assert request.method == "POST"
        writes.append(request.headers["Idempotency-Key"])
        return web.json_response({}, status=504)

    try:
        adapter.client.api_url = await serve(native)
        service = module("moments")
        for _ in range(2):
            reply = await service.run_moment_command(event, service.POST_MOMENT)
            assert "请勿重复提交" in reply
        assert len(writes) == 1
        row = adapter.state.action_intent("a", "peer", "m1")
        assert row["status"] == "needs_review"
        assert row["key"] == writes[0]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "handler, body, method",
    [
        ("post_moment", "/发朋友圈 测试", "post_moment"),
        ("delete_moment", "/删朋友圈 123", "delete_moment"),
    ],
)
async def test_moment_command_requires_restarting_old_client(
    serve, tmp_path, monkeypatch, handler, body, method
):
    adapter, event, _ = await tool_event(serve, tmp_path, msg=message(body=body))
    event.role = "admin"
    monkeypatch.delattr(type(adapter.client), method)

    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        response = [item async for item in getattr(plugin, handler)(event)]
        assert "重启 AstrBot" in response[0].chain[0].text
        assert adapter.state.action_intent("a", "peer", "m1") is None
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("status", [200, 504])
async def test_delete_moment_validates_receipt_and_never_repeats(serve, tmp_path, status):
    adapter, event, _ = await tool_event(serve, tmp_path, msg=message(body="删朋友圈 123"))
    event.role = "admin"
    calls = []

    async def native(request):
        assert request.path.endswith("/moments/123")
        assert request.method == "DELETE"
        assert "Idempotency-Key" not in request.headers
        calls.append(request.path)
        return web.json_response({"id": "123", "profileError": None}, status=status)

    try:
        adapter.client.api_url = await serve(native)
        service = module("moments")
        first = await service.run_moment_command(event, service.DELETE_MOMENT)
        second = await service.run_moment_command(event, service.DELETE_MOMENT)
        assert ("已删除" if status == 200 else "请勿重复提交") in first
        assert first == second
        assert len(calls) == 1
    finally:
        await adapter.terminate()
