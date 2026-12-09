"""Read-only Plugin Views API, using real AstrBot request/response contracts."""

import json

import pytest
from aiohttp import web
from conftest import module


def plugin(robots):
    from astrbot.api.star import Context

    context = Context.__new__(Context)
    context._config = {"platform": robots}
    context.registered_web_apis = []
    return module("main").WeChatNativePlugin(context), context


def saved_robot(url, **updates):
    return {
        "id": "native-1",
        "type": "wechat_native",
        "enable": False,
        "server_url": url,
        "account_id": "a",
        "token": "synthetic-view-token",
        **updates,
    }


async def api(context, endpoint, query=""):
    from astrbot.api.web import PluginRequest, bind_request_context
    from starlette.requests import Request

    path = "/astrbot_plugin_wechat_native/connection/" + endpoint
    matches = [
        (handler, methods)
        for route, handler, methods, _ in context.registered_web_apis
        if route == path
    ]
    assert len(matches) == 1, f"missing registered connection API: {endpoint}"
    handler, methods = matches[0]
    assert methods == ["GET"]
    req = Request(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "query_string": query.encode(),
            "headers": [],
        }
    )
    with bind_request_context(PluginRequest(req)):
        response = await handler()
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return json.loads(response.body)


async def test_lists_saved_bots_including_disabled_without_exposing_credentials():
    _, context = plugin(
        [
            saved_robot("https://secret-host.example"),
            {"type": "telegram", "id": "other", "token": "other-token"},
            saved_robot("http://other", id="native-2", token_file="/private/token"),
        ]
    )
    assert await api(context, "bots") == {"bots": [{"id": "native-1"}, {"id": "native-2"}]}


async def test_connected_uses_saved_settings_and_only_two_gets(serve, tmp_path):
    calls = []

    async def handler(req):
        calls.append((req.method, req.raw_path))
        assert req.headers["Authorization"] == "Bearer synthetic-file-token"
        if req.path == "/prefix/v1/status":
            return web.json_response({"state": "ready", "serverId": "s1"})
        return web.json_response(
            {
                "id": "account/a",
                "authenticated": True,
                "connection": "online",
                "ownUsername": "private-username",
            }
        )

    url = await serve(handler)
    token_file = tmp_path / "token"
    token_file.write_text("synthetic-file-token\n")
    robot = saved_robot(url + "/prefix", account_id="account/a", token_file=str(token_file))
    _, context = plugin([robot])
    before = dict(robot)
    result = await api(context, "check", "bot_id=native-1&server_url=http://untrusted.invalid")
    assert result == {"state": "connected", "wechat_online": True, "reason": "",
                      "health": "online", "auth_state": "authenticated"}
    assert calls == [("GET", "/prefix/v1/status"), ("GET", "/prefix/v1/accounts/account%2Fa")]
    assert robot == before
    assert not list(tmp_path.glob("*.sqlite3"))
    assert "token" not in json.dumps(result)
    assert "private-username" not in json.dumps(result)


@pytest.mark.parametrize(
    "status,account,want_online,reason",
    [
        (
            {"state": "ready"},
            {"id": "a", "authenticated": False, "connection": "disconnected"},
            False,
            "微信账号尚未登录",
        ),
        (
            {"state": "ready"},
            {"id": "a", "authenticated": True, "connection": "reconnecting"},
            False,
            "微信账号当前不在线",
        ),
        (
            {"state": "ready"},
            {"id": "foreign", "authenticated": True, "connection": "online"},
            None,
            "Account ID 与 Native 返回的账号不一致",
        ),
        ({"state": "starting"}, {}, None, "Native 服务尚未就绪"),
        ({}, {}, None, "Native 服务响应无效"),
        ({"state": "ready"}, {}, None, "Native 账号响应无效"),
    ],
)
async def test_short_failure_reasons(serve, status, account, want_online, reason):
    async def handler(req):
        return web.json_response(status if req.path.endswith("/status") else account)

    url = await serve(handler)
    _, context = plugin([saved_robot(url)])
    assert await api(context, "check", "bot_id=native-1") == {
        "state": "connected" if want_online is False else "failed",
        "wechat_online": want_online,
        "reason": reason,
        "health": "offline" if want_online is False else "unavailable",
        "auth_state": ("authenticated" if account.get("authenticated") is True
                       else "unauthenticated") if want_online is False else "unknown",
    }


@pytest.mark.parametrize(
    "status,reason",
    [
        (401, "Native Token 无效或已过期"),
        (403, "Native Token 无权读取服务或该账号"),
        (404, "Native API 地址或 Account ID 不存在"),
        (503, "Native 服务暂时不可用"),
    ],
)
async def test_http_failure_never_exposes_error_body(serve, status, reason):
    paths = []

    async def handler(req):
        paths.append(req.path)
        return web.Response(status=status, text="synthetic-view-token /secret/path PRIVATE CHAT")

    url = await serve(handler)
    _, context = plugin([saved_robot(url)])
    assert await api(context, "check", "bot_id=native-1") == {
        "state": "failed",
        "wechat_online": None,
        "reason": reason,
        "health": "unavailable",
        "auth_state": "unknown",
    }
    assert paths == ["/v1/status"]


async def test_missing_or_wrong_robot_never_requests_native():
    _, context = plugin([{"id": "other", "type": "telegram", "server_url": "http://invalid"}])
    for query in ("", "bot_id=other", "bot_id=unknown"):
        result = await api(context, "check", query)
        assert result["state"] == "failed"
        assert result["reason"] == "请选择已保存的 WeChat Native 机器人"


async def test_invalid_or_unreadable_configuration_is_safe():
    for robot in (
        saved_robot("file:///secret-token"),
        saved_robot("http://unreachable.invalid", token=""),
        saved_robot("http://unreachable.invalid", token_file="/missing/synthetic-token"),
    ):
        _, context = plugin([robot])
        result = await api(context, "check", "bot_id=native-1")
        assert result == {
            "state": "failed",
            "wechat_online": None,
            "reason": "连接配置无效，请检查地址、Account ID 和 Token 配置",
            "health": "unavailable",
            "auth_state": "unknown",
        }


async def test_each_check_reads_latest_saved_configuration(serve):
    calls = []

    async def handler(req):
        calls.append(req.headers["Authorization"])
        return web.json_response(
            {"state": "ready"}
            if req.path.endswith("status")
            else {"id": "a", "authenticated": True, "connection": "online"}
        )

    url = await serve(handler)
    _, context = plugin([saved_robot(url)])
    await api(context, "check", "bot_id=native-1")
    context._config["platform"][0]["token"] = "new-synthetic-token"
    await api(context, "check", "bot_id=native-1")
    assert calls == ["Bearer synthetic-view-token"] * 2 + ["Bearer new-synthetic-token"] * 2


async def test_connection_view_is_listed_in_astrbot_plugin_pages():
    from types import SimpleNamespace

    from astrbot.core.star.star_manager import PluginManager
    from astrbot.dashboard.services.plugin_page_service import PluginPageService
    from conftest import ROOT

    metadata = PluginManager._load_plugin_metadata(str(ROOT))
    assert metadata is not None
    metadata.root_dir_name = ROOT.name
    service = PluginPageService(SimpleNamespace(plugin_store_path=str(ROOT.parent)))
    pages = await service.serialize_plugin_pages(metadata)
    assert [page["name"] for page in pages] == ["connection"]
    assert pages[0]["title"] == "WeChat Native 面板"
    assert pages[0]["target"] == "plugin_page"
    assert await service.resolve_plugin_page_file(metadata, "connection", "") == (
        ROOT / "views" / "connection" / "index.html"
    )


async def test_panel_reads_journal_without_recovering_or_requiring_token(tmp_path, monkeypatch):
    from astrbot.api.star import StarTools

    state_module = module("state")
    monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)
    robot = saved_robot("http://native.example", token_file="/unreadable/token")
    _, context = plugin([robot])
    path = state_module.state_path(tmp_path, "http://native.example/v1", "a", "native-1")
    state = state_module.StateStore(path)
    try:
        state.accept("1", "m1", "p", "1", "queued")
        result = await api(context, "panel", "bot_id=native-1")
        assert result["statistics"]["today"]["received"] == 1
        assert result["statistics"]["pending_review"] == 0
        assert result["config"]["enable_private_reply"] is True
        assert result["config"]["allowed_users"] == 0
        assert state.message_status("m1") == "queued"
        text = json.dumps(result)
        for secret in ("unreadable", "synthetic-view-token", "native.example", "m1"):
            assert secret not in text
    finally:
        state.close()


async def test_panel_empty_wrong_robot_and_invalid_config_are_safe(tmp_path, monkeypatch):
    from astrbot.api.star import StarTools

    monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)
    _, context = plugin([saved_robot("http://native.example")])
    result = await api(context, "panel", "bot_id=native-1")
    assert result["statistics"]["available"] is False
    assert not list(tmp_path.iterdir())
    assert (await api(context, "panel", "bot_id=other"))["reason"]
    context._config["platform"][0]["server_url"] = "invalid"
    assert (await api(context, "panel", "bot_id=native-1"))["reason"]


async def test_panel_token_attribution_and_name_resolution_with_cache(serve, tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from astrbot.api.star import StarTools
    from astrbot.core.db.po import ChatRequestStat, UmoAlias
    from astrbot.core.db.sqlite import SQLiteDatabase

    state_module = module("state")
    event_module = module("event")
    monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)

    native_calls = []

    async def handler(req):
        native_calls.append((req.method, req.path))
        if req.path == "/v1/accounts/acct-1/groups/g2@chatroom":
            return web.json_response(
                {
                    "roomId": "g2@chatroom",
                    "accountId": "acct-1",
                    "displayName": "产品研发群",
                }
            )
        if req.path == "/v1/accounts/acct-1/contacts":
            return web.json_response(
                {
                    "items": [
                        {
                            "id": "wxid_bob",
                            "username": "wxid_bob",
                            "accountId": "acct-1",
                            "relation": "friend",
                            "displayName": "鲍勃备注",
                        }
                    ],
                    "nextCursor": None,
                }
            )
        return web.Response(status=404)

    url = await serve(handler)
    robot = saved_robot(
        url,
        account_id="acct-1",
        allowed_groups=["g1@chatroom"],
        unique_session=True,
    )
    _, context = plugin([robot])
    db = SQLiteDatabase(str(tmp_path / "astrbot.db"))
    await db.initialize()
    context._db = db

    class FakeStar:
        def __init__(self, plugin_id, name, display_name):
            self.plugin_id = plugin_id
            self.name = name
            self.display_name = display_name

    context.get_all_stars = lambda: [
        FakeStar("author/weather", "weather", "天气插件"),
    ]

    path = state_module.state_path(tmp_path, url + "/v1", "acct-1", "native-1")
    state = state_module.StateStore(path)
    try:
        state.accept("1", "m1", "g1@chatroom", "s1", "replied")
        state.accept("2", "m2", "g2@chatroom", "s2", "ignored")
        state.accept("3", "m3", "wxid_bob", "s3", "replied")

        now_utc = datetime.now(UTC).replace(tzinfo=None)
        g1_sid = event_module.session_id("acct-1", "g1@chatroom", "wxid_u1")
        g1_umo_user = f"native-1:GroupMessage:{g1_sid}"
        g1_umo_base = f"native-1:GroupMessage:{event_module.session_id('acct-1', 'g1@chatroom')}"
        bob_umo = f"native-1:FriendMessage:{event_module.session_id('acct-1', 'wxid_bob')}"
        other_bot_umo = f"native-2:FriendMessage:{event_module.session_id('acct-1', 'wxid_bob')}"
        other_acct_sid = event_module.session_id("acct-other", "wxid_bob")
        other_acct_umo = f"native-1:FriendMessage:{other_acct_sid}"

        async with db.get_db() as session, session.begin():
            session.add_all(
                [
                    UmoAlias(
                        umo=g1_umo_base,
                        creator_sender_id="admin",
                        auto_name="g1@chatroom",
                        user_alias="核心测试群",
                    ),
                    UmoAlias(
                        umo=g1_umo_user,
                        creator_sender_id="wxid_u1",
                        auto_name="林工",
                        user_alias="",
                    ),
                    ChatRequestStat(
                        created_at=now_utc,
                        provider_id="p1",
                        provider_model="m",
                        umo=g1_umo_user,
                        plugin_id=None,
                        status="completed",
                        token_input_other=600,
                        token_input_cached=400,
                        token_output=200,
                        duration=0.5,
                    ),
                    ChatRequestStat(
                        created_at=now_utc,
                        provider_id="p1",
                        provider_model="m",
                        umo=g1_umo_base,
                        plugin_id="neozhu/astrbot_plugin_wechat_native",
                        status="completed",
                        token_input_other=300,
                        token_input_cached=0,
                        token_output=100,
                        duration=0.4,
                    ),
                    ChatRequestStat(
                        created_at=now_utc,
                        provider_id="p1",
                        provider_model="m",
                        umo=bob_umo,
                        plugin_id="author/weather",
                        status="completed",
                        token_input_other=150,
                        token_input_cached=50,
                        token_output=50,
                        duration=0.2,
                    ),
                    # Cross-bot and cross-account rows MUST be excluded.
                    ChatRequestStat(
                        created_at=now_utc,
                        provider_id="p1",
                        provider_model="m",
                        umo=other_bot_umo,
                        plugin_id=None,
                        status="completed",
                        token_input_other=99999,
                        token_input_cached=0,
                        token_output=1,
                        duration=0.1,
                    ),
                    ChatRequestStat(
                        created_at=now_utc,
                        provider_id="p1",
                        provider_model="m",
                        umo=other_acct_umo,
                        plugin_id=None,
                        status="completed",
                        token_input_other=88888,
                        token_input_cached=0,
                        token_output=1,
                        duration=0.1,
                    ),
                ]
            )

        res1 = await api(context, "panel", "bot_id=native-1&days=1")
        tokens = res1["tokens"]
        assert tokens["available"] is True
        assert tokens["range_days"] == 1
        assert tokens["total_tokens"] == 1850
        assert tokens["calls"] == 3
        assert tokens["by_scene"] == {
            "group": {"tokens": 1600, "calls": 2},
            "private": {"tokens": 250, "calls": 1},
        }
        assert [p["label"] for p in tokens["by_plugin"]] == [
            "主对话 Agent",
            "WeChat Native 内置能力",
            "天气插件",
        ]

        threads = {t["thread"]: t for t in res1["statistics"]["threads"]}
        assert threads["g1@chatroom"]["name"] == "核心测试群"
        assert threads["g1@chatroom"]["whitelisted"] is True
        assert threads["g1@chatroom"]["tokens"] == 1600
        assert threads["g1@chatroom"]["sessions"][0]["label"] == "林工"
        assert threads["g2@chatroom"]["name"] == "产品研发群"
        assert threads["wxid_bob"]["name"] == "鲍勃备注"
        assert threads["wxid_bob"]["tokens"] == 250

        calls_after_first = list(native_calls)
        assert ("GET", "/v1/accounts/acct-1/groups/g2@chatroom") in calls_after_first
        assert ("GET", "/v1/accounts/acct-1/contacts") in calls_after_first

        # Second call within TTL must reuse in-memory name cache (no repeat HTTP calls).
        await api(context, "panel", "bot_id=native-1&days=7")
        assert native_calls == calls_after_first
        assert "synthetic-view-token" not in json.dumps(res1)
    finally:
        state.close()
        await db.engine.dispose()


async def test_panel_today_and_calendar_month_follow_server_local_dates(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from astrbot.api.star import StarTools
    from astrbot.core.db.po import ChatRequestStat
    from astrbot.core.db.sqlite import SQLiteDatabase

    state_module = module("state")
    event_module = module("event")
    local_times = [
        (datetime(2026, 11, 30, 23, 59, 59), 1000),
        (datetime(2026, 12, 1), 100),
        (datetime(2026, 12, 2, 8), 20),
        (datetime(2026, 12, 31, 8), 3),
        (datetime(2027, 1, 1), 10000),
    ]
    current = local_times[0][0]

    class Clock(datetime):
        @classmethod
        def now(cls):
            return current

    monkeypatch.setattr(state_module, "datetime", Clock)
    monkeypatch.setattr(module("connection_view"), "datetime", Clock, raising=False)
    monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)
    url = "http://native.example"
    _, context = plugin([saved_robot(url, token_file=str(tmp_path / "missing-token"))])
    db = SQLiteDatabase(str(tmp_path / "astrbot.db"))
    await db.initialize()
    context._db = db
    state = state_module.StateStore(state_module.state_path(tmp_path, url + "/v1", "a", "native-1"))
    try:
        umo = f"native-1:FriendMessage:{event_module.session_id('a', 'wxid_alice')}"
        async with db.get_db() as session, session.begin():
            for i, (current, tokens) in enumerate(local_times, start=1):
                state.accept(str(i), f"m{i}", "wxid_alice", "wxid_alice", "replied")
                session.add(
                    ChatRequestStat(
                        created_at=current.astimezone(UTC).replace(tzinfo=None),
                        provider_id="p1",
                        provider_model="m",
                        umo=umo,
                        status="completed",
                        token_input_other=tokens,
                        duration=0.1,
                    )
                )

        current = datetime(2026, 12, 2, 12)
        month = await api(context, "panel", "bot_id=native-1&period=month")
        assert month["tokens"]["total_tokens"] == 120
        assert month["statistics"]["summary"]["received"] == 2
        trend = {day["date"]: day for day in month["statistics"]["daily_split"]}
        assert trend["2026-11-30"]["tokens"] == 1000
        assert month["statistics"]["month_token_dates"] == [
            f"2026-12-{day:02d}" for day in range(1, 32)
        ]
        assert month["statistics"]["threads"][0]["monthly_tokens"] == {
            "2026-12-01": 100,
            "2026-12-02": 20,
        }

        today = await api(context, "panel", "bot_id=native-1&period=today")
        assert today["tokens"]["total_tokens"] == 20
        assert today["statistics"]["summary"]["received"] == 1
        assert today["statistics"]["threads"][0]["monthly_tokens"] == {
            "2026-12-01": 100,
            "2026-12-02": 20,
        }

        current = datetime(2026, 12, 31, 12)
        today = await api(context, "panel", "bot_id=native-1&period=today")
        assert today["tokens"]["total_tokens"] == 3
        assert today["statistics"]["threads"][0]["monthly_tokens"] == {
            "2026-12-01": 100,
            "2026-12-02": 20,
            "2026-12-31": 3,
        }

        month = await api(context, "panel", "bot_id=native-1&period=month")
        assert month["tokens"]["total_tokens"] == 123
        assert month["statistics"]["summary"]["received"] == 3
        assert month["statistics"]["threads"][0]["tokens"] == 123
    finally:
        state.close()
        await db.engine.dispose()
