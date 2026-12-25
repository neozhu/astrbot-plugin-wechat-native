"""Connection recovery contracts against isolated Native HTTP servers."""

import asyncio
import copy
import io

import pytest
from aiohttp import web
from astrbot.api import logger  # noqa: F401
from conftest import module
from PIL import Image


class MemoryKV:
    def __init__(self):
        self.data = {}
        self.fail = False

    async def get_kv_data(self, key, default=None):
        return copy.deepcopy(self.data.get(key, default))

    async def put_kv_data(self, key, value):
        if self.fail:
            raise OSError("SENSITIVE KV FAILURE")
        self.data[key] = copy.deepcopy(value)

    async def delete_kv_data(self, key):
        self.data.pop(key, None)


def robot(url="http://native.example", **updates):
    return {
        "id": "native-1",
        "type": "wechat_native",
        "enable": True,
        "server_url": url,
        "account_id": "a",
        "token": "synthetic-read-token",
        **updates,
    }


def operation(state="awaiting_scan", generation=1, **updates):
    return {
        "id": "op-1",
        "accountId": "a",
        "kind": "login",
        "state": state,
        "result": {"qrAvailable": state == "awaiting_scan", "qrGeneration": generation},
        "createdAt": "2026-11-12T10:00:00Z",
        "updatedAt": "2026-11-12T10:00:00Z",
        **updates,
    }


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(buffer, "PNG")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "authenticated,connection,health,auth_state",
    [
        (False, "disconnected", "offline", "unauthenticated"),
        (True, "reconnecting", "offline", "authenticated"),
        (True, "online", "online", "authenticated"),
        ("false", "online", "unavailable", "unknown"),
    ],
)
async def test_shared_probe_requires_strict_account_online(
    serve,
    authenticated,
    connection,
    health,
    auth_state,
):
    async def handler(req):
        assert req.method == "GET"
        assert req.headers["Authorization"] == "Bearer synthetic-read-token"
        return web.json_response(
            {"state": "ready"}
            if req.path.endswith("status")
            else {
                "id": "a",
                "authenticated": authenticated,
                "connection": connection,
            }
        )

    result = await module("connection_probe").probe_connection(robot(await serve(handler)))
    assert result.health == health
    assert result.auth_state == auth_state


async def test_native_login_uses_canonical_routes_body_and_admin_token(serve):
    calls = []
    image = png()

    async def handler(req):
        calls.append((req.method, req.raw_path))
        if req.path not in {
            "/v1/accounts/a/auth/login",
            "/v1/accounts/a/operations/op-1",
            "/v1/accounts/a/operations/op-1/qr",
        }:
            raise web.HTTPNotFound()
        assert req.headers["Authorization"] == "Bearer synthetic-admin-token"
        if req.method == "POST":
            assert req.headers["Idempotency-Key"] == "durable-key"
            assert await req.json() == {
                "strategy": "auto",
                "allowQr": True,
                "forceQr": False,
                "timeoutSeconds": 900,
                "qrRefresh": {"mode": "auto", "maxRefreshes": 3},
            }
            return web.json_response(operation(), status=202)
        if req.path.endswith("/qr"):
            return web.Response(body=image, content_type="image/png")
        return web.json_response(operation())

    native = module("native_client")
    async with native.NativeClient(await serve(handler) + "/v1", "a", "synthetic-admin-token") as c:
        assert (await c.start_login("durable-key"))["id"] == "op-1"
        assert (await c.login_status("op-1"))["kind"] == "login"
        assert await c.login_qr("op-1", 1) == image
    assert calls == [
        ("POST", "/v1/accounts/a/auth/login"),
        ("GET", "/v1/accounts/a/operations/op-1"),
        ("GET", "/v1/accounts/a/operations/op-1/qr?generation=1"),
    ]


@pytest.mark.parametrize(
    "body,mime,status",
    [
        (b"<html>SENSITIVE</html>", "text/html", 200),
        (b"\x89PNG\r\n\x1a\nSENSITIVE", "image/png", 200),
        (b"not png", "image/png", 200),
        (b"x" * (1024 * 1024 + 1), "image/png", 200),
        (b"", "image/png", 409),
        (b"", "image/png", 302),
    ],
)
async def test_native_login_rejects_unsafe_qr(serve, caplog, body, mime, status):
    caplog.set_level("INFO")

    async def handler(req):
        return web.Response(
            body=body,
            content_type=mime,
            status=status,
            headers={"Location": "http://untrusted.invalid"},
        )

    native = module("native_client")
    async with native.NativeClient(await serve(handler) + "/v1", "a", "admin") as c:
        with pytest.raises(native.NativeAPIError):
            await c.login_qr("op-1", 1)
    assert "SENSITIVE" not in caplog.text and "not png" not in caplog.text


@pytest.mark.parametrize(
    "updates",
    [
        {"id": "foreign"},
        {"accountId": "foreign"},
        {"kind": "logout"},
        {"result": {"qrAvailable": "true", "qrGeneration": 1}},
        {"result": {"qrAvailable": True, "qrGeneration": True}},
        {"result": {"qrAvailable": True, "qrGeneration": "1"}},
    ],
)
async def test_native_login_validates_operation_identity_and_qr_types(serve, updates):
    async def handler(req):
        return web.json_response(operation(**updates))

    native = module("native_client")
    async with native.NativeClient(await serve(handler) + "/v1", "a", "admin") as c:
        with pytest.raises(native.NativeAPIError):
            await c.login_status("op-1")


@pytest.mark.parametrize("state", ["starting", "resuming", "authenticating"])
async def test_native_v230_pre_qr_states_can_start_and_resume(serve, tmp_path, state):
    bot, data = await login_server(serve, tmp_path)
    data["operation"] = operation(state, result={})
    login = module("login_session")
    manager = login.LoginSessionManager(data["kv"])
    assert await manager.start(bot) == {"state": state, "qr_available": False}
    manager = login.LoginSessionManager(data["kv"])
    assert await manager.status(bot) == {"state": state, "qr_available": False}
    assert len(data["posts"]) == 1


async def test_native_malformed_state_raises_safe_transport_error(serve):
    async def handler(req):
        return web.json_response(operation(state={"private": "untrusted"}))

    native = module("native_client")
    async with native.NativeClient(await serve(handler) + "/v1", "a", "admin") as client:
        with pytest.raises(native.NativeAPIError):
            await client.login_status("op-1")


async def login_server(serve, tmp_path, *, authenticated=False, lost=False):
    state = {
        "posts": [],
        "bodies": [],
        "gets": 0,
        "operation": operation(),
        "authenticated": authenticated,
    }
    token_file = tmp_path / "admin"
    token_file.write_text("synthetic-admin-token")

    async def handler(req):
        if req.path.endswith("/status"):
            return web.json_response({"state": "ready"})
        if req.path == "/v1/accounts/a":
            return web.json_response(
                {"id": "a", "authenticated": state["authenticated"], "connection": "reconnecting"}
            )
        assert req.headers["Authorization"] == "Bearer synthetic-admin-token"
        stage = "start" if req.method == "POST" else "qr" if req.path.endswith("/qr") else "status"
        failure = state.get("http_errors", {}).get(stage)
        if failure:
            status, code = failure
            return web.json_response(
                {"error": {"code": code, "message": "SENSITIVE SERVER BODY"}}, status=status
            )
        if req.method == "POST":
            key = req.headers["Idempotency-Key"]
            state["posts"].append(key)
            state["bodies"].append(await req.json() if req.can_read_body else None)
            assert any(v.get("idempotency_key") == key for v in state["kv"].data.values())
            if lost and len(state["posts"]) == 1:
                return web.Response(text="lost response", status=502)
            return web.json_response(state["operation"], status=202)
        state["gets"] += 1
        if req.path.endswith("/qr"):
            return web.Response(body=png(), content_type="image/png")
        if "/account-operations/" in req.path:
            state["authenticated"] = False
            return web.json_response(state["logout_receipt"])
        return web.json_response(state["operation"])

    bot = robot(await serve(handler), admin_token_file=str(token_file))
    state["kv"] = MemoryKV()
    return bot, state


async def test_login_parallel_starts_restart_and_explicit_terminal_retry(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path)
    login = module("login_session")
    manager = login.LoginSessionManager(state["kv"])
    results = await asyncio.gather(*(manager.start(bot) for _ in range(5)))
    assert all(r["state"] == "awaiting_scan" for r in results)
    assert len(state["posts"]) == 1
    manager = login.LoginSessionManager(state["kv"])
    assert (await manager.start(bot))["qr_generation"] == 1
    assert len(state["posts"]) == 1
    state["operation"] = operation("expired")
    assert (await manager.start(bot))["state"] == "expired"
    assert (await manager.start(bot))["state"] == "expired"
    assert len(state["posts"]) == 1
    state["operation"] = operation(id="op-2")
    assert (await manager.start(bot, retry=True))["state"] == "awaiting_scan"
    assert len(set(state["posts"])) == 2
    assert "synthetic-admin-token" not in str(state["kv"].data)


async def test_login_lost_post_response_reuses_persisted_key(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, lost=True)
    login = module("login_session")
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot)
    result = await login.LoginSessionManager(state["kv"]).start(bot)
    assert result["state"] == "awaiting_scan"
    assert len(state["posts"]) == 2 and len(set(state["posts"])) == 1


async def test_login_kv_failure_prevents_post_and_authenticated_account_never_logs_in(
    serve, tmp_path
):
    bot, state = await login_server(serve, tmp_path)
    login = module("login_session")
    state["kv"].fail = True
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot)
    assert state["posts"] == []
    state["kv"].fail = False
    state["authenticated"] = True
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot)
    assert state["posts"] == []


async def test_login_qr_checks_current_generation_and_terminal_state(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path)
    login = module("login_session")
    manager = login.LoginSessionManager(state["kv"])
    await manager.start(bot)
    assert (await manager.qr(bot, 1))["image"].startswith("data:image/png;base64,")
    state["operation"] = operation(generation=2)
    with pytest.raises(login.LoginError):
        await manager.qr(bot, 1)
    assert (await manager.qr(bot, 2))["generation"] == 2
    state["operation"] = operation("succeeded")
    with pytest.raises(login.LoginError):
        await manager.qr(bot, 2)


async def web_login(context, endpoint, *, username="admin", data=None, query="", method="GET"):
    import json

    from astrbot.api.web import PluginRequest, bind_request_context
    from starlette.requests import Request

    path = "/astrbot_plugin_wechat_native/connection/login/" + endpoint
    routes = [(h, methods) for p, h, methods, _ in context.registered_web_apis if p == path]
    assert len(routes) == 1, "missing privileged login API"
    handler, methods = routes[0]
    assert methods == [method]

    async def receive():
        return {"type": "http.request", "body": json.dumps(data).encode()}

    req = Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": query.encode(),
            "headers": [],
        },
        receive,
    )
    with bind_request_context(PluginRequest(req, username=username)):
        response = await handler()
    assert response.headers["cache-control"] == "no-store"
    return response.status_code, json.loads(response.body)


@pytest.mark.parametrize("username", [None, "viewer", "api_key:admin"])
async def test_login_web_api_requires_actual_dashboard_account(username):
    from test_connection_view import plugin

    _, context = plugin([robot()])
    context._config["dashboard"] = {"username": "admin"}
    for endpoint in ("start", "status", "qr", "logout"):
        status, result = await web_login(
            context,
            endpoint,
            username=username,
            method="POST" if endpoint in ("start", "logout") else "GET",
        )
        assert status in (401, 403)
        assert "image" not in result


async def test_login_web_api_fail_closed_and_rejects_disabled_bots_and_control_parameters():
    from test_connection_view import plugin

    _, context = plugin([robot(enable=False)])
    status, _ = await web_login(context, "start", data={"bot_id": "native-1"}, method="POST")
    assert status == 403
    context._config["dashboard"] = {"username": "admin"}
    for data in (
        {"bot_id": "native-1"},
        {"bot_id": "unknown"},
        {"bot_id": "native-1", "api_url": "http://untrusted.invalid"},
    ):
        status, _ = await web_login(context, "start", data=data, method="POST")
        assert status in (400, 404)


async def test_login_web_success_returns_only_safe_metadata_and_png(serve, tmp_path):
    from test_connection_view import plugin

    bot, state = await login_server(serve, tmp_path)
    instance, context = plugin([bot])
    instance.login_sessions.kv = state["kv"]
    context._config["dashboard"] = {"username": "admin"}
    status, result = await web_login(context, "start", data={"bot_id": "native-1"}, method="POST")
    assert status == 200
    assert result == {"state": "awaiting_scan", "qr_available": True, "qr_generation": 1}
    status, result = await web_login(context, "qr", query="bot_id=native-1&generation=1")
    assert status == 200 and result["generation"] == 1
    assert set(result) == {"generation", "image"}
    for query in (
        "bot_id=native-1&generation=true",
        "bot_id=native-1&generation=1&generation=2",
        "bot_id=native-1&generation=1&operationId=foreign",
    ):
        status, _ = await web_login(context, "qr", query=query)
        assert status == 400


async def test_login_identity_change_does_not_resume_old_operation(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path)
    manager = module("login_session").LoginSessionManager(state["kv"])
    await manager.start(bot)
    changed = {**bot, "account_id": "new-account"}
    assert await manager.status(changed) == {"state": "idle", "qr_available": False}
    assert state["gets"] == 0


async def test_missing_admin_token_never_uses_read_token(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path)
    bot["admin_token_file"] = str(tmp_path / "missing-admin-token")
    login = module("login_session")
    with pytest.raises(login.LoginError, match="Admin Token"):
        await login.LoginSessionManager(state["kv"]).start(bot)
    assert state["posts"] == []


@pytest.mark.parametrize("status", [401, 403, 503])
async def test_unavailable_native_never_starts_login(serve, status, tmp_path):
    calls = []

    async def handler(req):
        calls.append(req.method)
        return web.Response(status=status, text="SENSITIVE RAW RESPONSE")

    login = module("login_session")
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(MemoryKV()).start(robot(await serve(handler)))
    assert calls == ["GET"]


async def test_login_conflict_reuses_original_key_without_cancelling_unknown_task(serve, tmp_path):
    keys, methods = [], []
    admin = tmp_path / "admin"
    admin.write_text("admin-token")

    async def handler(req):
        methods.append(req.method)
        if req.method == "POST":
            keys.append(req.headers["Idempotency-Key"])
            return web.json_response({"error": {"code": "operation_in_progress"}}, status=409)
        return web.json_response(
            {"state": "ready"}
            if req.path.endswith("status")
            else {
                "id": "a",
                "authenticated": False,
                "connection": "disconnected",
            }
        )

    bot = robot(await serve(handler), admin_token_file=str(admin))
    login, kv = module("login_session"), MemoryKV()
    for retry in (False, True):
        with pytest.raises(login.LoginError) as error:
            await login.LoginSessionManager(kv).start(bot, retry=retry)
        assert error.value.status == 409
    assert len(keys) == 2 and len(set(keys)) == 1
    assert "DELETE" not in methods


@pytest.mark.parametrize(
    "code",
    [
        "profile_network_routing_unavailable",
        "SENSITIVE TOKEN",
        {"private": "SENSITIVE"},
        ["SENSITIVE"],
        None,
    ],
)
async def test_failed_login_returns_safe_result_without_diagnostics(serve, tmp_path, caplog, code):
    caplog.set_level("INFO")
    bot, state = await login_server(serve, tmp_path)
    state["operation"] = operation(
        "failed",
        result={
            "code": code,
            "message": "SENSITIVE PROFILE PATH AND TOKEN",
            "qr": "PRIVATE QR",
        },
    )
    manager = module("login_session").LoginSessionManager(state["kv"])
    result = await manager.start(bot)
    assert result == {"state": "failed", "qr_available": False}
    assert "SENSITIVE" not in caplog.text and "PRIVATE QR" not in caplog.text
    assert "synthetic-admin-token" not in caplog.text
    assert state["gets"] == 0


async def test_terminal_login_status_reuses_cached_result_without_diagnostics(
    serve, tmp_path, caplog
):
    caplog.set_level("INFO")
    bot, state = await login_server(serve, tmp_path)
    manager = module("login_session").LoginSessionManager(state["kv"])
    await manager.start(bot)
    caplog.clear()
    state["operation"] = operation("failed", result={"code": "login_failed"})
    assert (await manager.status(bot))["state"] == "failed"
    assert (await manager.status(bot))["state"] == "failed"
    assert "Native 登录诊断" not in caplog.text
    assert state["gets"] == 1


@pytest.mark.parametrize(
    "service,service_code,diagnostic",
    [
        ("saved_device_login", -100, {"service": "saved_device_login", "service_code": -100}),
        ("SENSITIVE", -100, {}),
        ({"private": "SENSITIVE"}, -100, {}),
        ("saved_device_login", True, {}),
        ("saved_device_login", 2**31, {}),
    ],
)
async def test_login_web_exposes_only_safe_service_rejection_after_restart(
    serve, tmp_path, caplog, service, service_code, diagnostic
):
    from test_connection_view import plugin

    bot, state = await login_server(serve, tmp_path)
    instance, context = plugin([bot])
    instance.login_sessions.kv = state["kv"]
    context._config["dashboard"] = {"username": "admin"}
    assert (await web_login(context, "start", data={"bot_id": "native-1"}, method="POST"))[0] == 200
    state["operation"] = operation(
        "failed",
        result={"service": service, "serviceCode": service_code, "message": "SENSITIVE RESPONSE"},
    )
    expected = {"state": "failed", "qr_available": False, **diagnostic}
    assert await web_login(context, "status", query="bot_id=native-1") == (200, expected)

    restarted, context = plugin([bot])
    restarted.login_sessions.kv = state["kv"]
    context._config["dashboard"] = {"username": "admin"}
    assert await web_login(context, "status", query="bot_id=native-1") == (200, expected)
    assert state["gets"] == 1
    assert "SENSITIVE" not in caplog.text and "SENSITIVE" not in repr(state["kv"].data)


@pytest.mark.parametrize(
    "stage,status,code,public_status",
    [
        ("start", 403, "insufficient_scope", 403),
        ("status", 503, "timeout", 502),
        ("qr", 409, "login_challenge_superseded", 409),
    ],
)
async def test_login_http_errors_are_safe_without_diagnostics(
    serve,
    tmp_path,
    caplog,
    stage,
    status,
    code,
    public_status,
):
    caplog.set_level("INFO")
    bot, state = await login_server(serve, tmp_path)
    login = module("login_session")
    manager = login.LoginSessionManager(state["kv"])
    if stage != "start":
        await manager.start(bot)
    state["http_errors"] = {stage: (status, code)}
    with pytest.raises(login.LoginError) as error:
        if stage == "qr":
            await manager.qr(bot, 1)
        elif stage == "status":
            await manager.status(bot)
        else:
            await manager.start(bot)
    assert error.value.status == public_status
    assert "Native 登录诊断" not in caplog.text
    assert "SENSITIVE SERVER BODY" not in caplog.text
    assert "synthetic-admin-token" not in caplog.text


async def test_explicit_qr_retry_bypasses_failed_saved_login(serve, tmp_path, caplog):
    caplog.set_level("INFO")
    bot, state = await login_server(serve, tmp_path)
    login = module("login_session")
    manager = login.LoginSessionManager(state["kv"])
    state["operation"] = operation("starting", result={})
    assert (await manager.start(bot))["state"] == "starting"
    state["operation"] = operation("resuming", result={"method": "active"})
    assert (await manager.status(bot))["state"] == "resuming"
    state["operation"] = operation("failed", result={"code": "login_failed"})
    assert (await manager.status(bot))["state"] == "failed"
    assert (await manager.start(bot))["state"] == "failed"
    assert len(state["posts"]) == 1

    state["operation"] = operation(id="op-qr")
    assert (await manager.start(bot, retry=True))["state"] == "awaiting_scan"
    assert state["bodies"][0]["strategy"] == "auto"
    assert state["bodies"][0]["forceQr"] is False
    assert state["bodies"][1] == {
        "strategy": "qr",
        "allowQr": True,
        "forceQr": True,
        "timeoutSeconds": 900,
        "qrRefresh": {"mode": "auto", "maxRefreshes": 3},
    }
    assert len(set(state["posts"])) == 2
    assert (await manager.qr(bot, 1))["image"].startswith("data:image/png;base64,")
    assert "Native 登录诊断" not in caplog.text


async def test_uncertain_qr_post_keeps_strategy_and_key_after_restart(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, lost=True)
    login = module("login_session")
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot, retry=True)
    assert (await login.LoginSessionManager(state["kv"]).start(bot))["state"] == "awaiting_scan"
    assert len(state["posts"]) == 2 and len(set(state["posts"])) == 1
    assert state["bodies"][0] == state["bodies"][1]
    assert state["bodies"][0]["strategy"] == "qr"
    assert state["bodies"][0]["forceQr"] is True


async def test_manual_retry_does_not_change_uncertain_auto_request(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, lost=True)
    login = module("login_session")
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot)
    await login.LoginSessionManager(state["kv"]).start(bot, retry=True)
    assert len(set(state["posts"])) == 1
    assert state["bodies"][0] == state["bodies"][1]
    assert state["bodies"][1]["strategy"] == "auto" and state["bodies"][1]["forceQr"] is False


async def test_qr_retry_does_not_replace_active_login(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path)
    manager = module("login_session").LoginSessionManager(state["kv"])
    await manager.start(bot)
    await manager.start(bot, retry=True)
    assert len(state["posts"]) == 1
    assert state["bodies"][0]["strategy"] == "auto"


async def test_legacy_pending_login_without_strategy_recovers_as_auto(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, lost=True)
    login = module("login_session")
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot)
    for record in state["kv"].data.values():
        record.pop("force_qr", None)
    await login.LoginSessionManager(state["kv"]).start(bot, retry=True)
    assert len(set(state["posts"])) == 1
    assert state["bodies"][0] == state["bodies"][1]


@pytest.mark.parametrize("value", ["true", 1, None])
async def test_corrupt_persisted_login_strategy_cannot_reach_native(serve, tmp_path, value):
    bot, state = await login_server(serve, tmp_path)
    login = module("login_session")
    manager = login.LoginSessionManager(state["kv"])
    await manager.start(bot)
    for record in state["kv"].data.values():
        record["force_qr"] = value
    with pytest.raises(login.LoginError):
        await login.LoginSessionManager(state["kv"]).start(bot, retry=True)
    assert len(state["posts"]) == 1 and state["gets"] == 0


async def test_native_logout_scoped_receipt(serve):
    async def handler(req):
        assert req.headers["Authorization"] == "Bearer synthetic-admin-token"
        if req.method == "POST":
            assert req.path == "/v1/accounts/a/logout"
            assert req.headers["Idempotency-Key"] == "durable-key"
            assert not await req.read()
            return web.json_response(operation("queued", kind="logout"), status=202)
        assert req.path == "/v1/accounts/a/account-operations/op-1"
        return web.json_response(operation("succeeded", kind="logout", accountId="other"))

    native = module("native_client")
    async with native.NativeClient(await serve(handler) + "/v1", "a", "synthetic-admin-token") as c:
        assert (await c.start_logout("durable-key"))["id"] == "op-1"
        with pytest.raises(native.NativeAPIError):
            await c.logout_status("op-1")


async def test_logout_admin_confirm_recover_and_force_qr(serve, tmp_path):
    from test_connection_view import plugin

    bot, state = await login_server(serve, tmp_path, authenticated=True, lost=True)
    instance, context = plugin([bot])
    instance.login_sessions.kv = state["kv"]
    context._config["dashboard"] = {"username": "admin"}
    state["operation"] = operation("queued", kind="logout")
    state["logout_receipt"] = operation(
        "succeeded", kind="logout", result={"localCommitted": True, "remoteOutcome": "confirmed"}
    )
    data = {"bot_id": bot["id"], "confirm": True}
    for invalid in ({"bot_id": bot["id"]}, dict(data, confirm=1), dict(data, account_id="b")):
        assert (await web_login(context, "logout", data=invalid, method="POST"))[0] == 400
    assert not state["posts"]
    status, result = await web_login(context, "logout", data=data, method="POST")
    assert status == 502 and "lost response" not in str(result)
    assert await web_login(context, "logout", data=data, method="POST") == (
        200,
        {"state": "logged_out", "remote_confirmed": True},
    )
    assert len(state["posts"]) == 2 and len(set(state["posts"])) == 1
    assert (await instance.login_sessions.start(bot))["state"] == "needs_login"
    assert len(state["posts"]) == 2
    state["operation"] = operation()
    await instance.login_sessions.start(bot, retry=True)
    assert state["bodies"][-1]["forceQr"] is True


async def test_logout_uncertain_only_checks_original_receipt(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, authenticated=True)
    manager = module("login_session").LoginSessionManager(state["kv"])
    state["operation"] = operation("queued", kind="logout")
    state["logout_receipt"] = operation("needs_review", kind="logout")
    for _ in range(2):
        with pytest.raises(module("login_session").LoginError):
            await manager.logout(bot)
    assert len(state["posts"]) == 1 and state["gets"] == 2


async def test_offline_refresh_does_not_submit_lost_logout(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, authenticated=True, lost=True)
    manager = module("login_session").LoginSessionManager(state["kv"])
    with pytest.raises(module("login_session").LoginError):
        await manager.logout(bot)
    state["authenticated"] = False
    assert (await manager.start(bot))["state"] == "needs_review"
    assert len(state["posts"]) == 1
    await manager.start(bot, retry=True)
    assert state["bodies"][-1]["forceQr"] is True
    assert any(v.get("idempotency_key") == state["posts"][0] for v in state["kv"].data.values())


async def test_native_manage_account_contract(serve):
    async def handler(req):
        assert req.headers["Authorization"] == "Bearer synthetic-admin-token"
        if req.method == "POST":
            assert req.path == "/v1/accounts"
            assert await req.json() == {"id": "wx_test"}
            return web.json_response({"id": "wx_test", "profilePath": "PRIVATE"}, status=201)
        assert req.method == "DELETE" and req.path == "/v1/accounts/wx_test"
        assert await req.json() == {"confirmAccountId": "wx_test"}
        return web.json_response({"accountId": "wx_test", "removed": True, "filesRetained": True})

    native = module("native_client")
    async with native.NativeClient(
        await serve(handler) + "/v1", "wx_test", "synthetic-admin-token"
    ) as client:
        assert await client.create_account() is None
        assert await client.remove_account() is None


async def account_panel(serve, tmp_path, *, ca_cert=""):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from test_connection_view import plugin

    class Config(dict):
        save_config = Mock()

    state = {"a": False}
    calls = []
    logout_posts = []
    status_overrides = {}

    async def handler(req):
        if req.path == "/v1/accounts/a/profile":
            assert req.headers["Authorization"] == "Bearer synthetic-read-token"
            assert not req.query
            return web.json_response(
                {
                    "accountId": "a",
                    "username": "PRIVATE",
                    "nickname": "A1",
                    "alias": "test-alias",
                    "avatarAvailable": True,
                    "signature": "PRIVATE",
                }
            )
        if req.path == "/v1/accounts/a/profile/avatar":
            return web.Response(body=png(), content_type="image/png")
        if "/account-operations/" in req.path or "/operations/" in req.path:
            if "/logout-" in req.path:
                account = req.path.split("/")[3]
                op_id = req.path.split("/")[-1]
                logout_state = state.get(
                    f"logout_state:{account}", state.get("logout_state", "succeeded")
                )
                remote = state.get("remote_outcome", "confirmed")
                if logout_state == "succeeded":
                    state[account] = False
                return web.json_response(
                    {
                        "id": op_id,
                        "accountId": account,
                        "kind": "logout",
                        "state": logout_state,
                        "result": {
                            "localCommitted": logout_state == "succeeded",
                            "remoteOutcome": remote,
                        },
                    }
                )
            if req.method == "DELETE":
                assert req.path == "/v1/accounts/a/account-operations/op-1"
                calls.append("cancel")
            state_name = "cancelled" if "cancel" in calls else "awaiting_scan"
            return web.json_response(operation(state_name))
        if req.path == "/v1/status":
            return web.json_response(
                {"serverId": state.get("server_id", "dev"), "state": "ready"}
            )
        if req.path.endswith("/logout") and req.method == "POST":
            account = req.path.split("/")[3]
            assert req.headers["Authorization"] == "Bearer synthetic-admin-token"
            assert req.headers.get("Idempotency-Key")
            calls.append("logout")
            logout_posts.append(account)
            logout_state = state.get(
                f"logout_state:{account}", state.get("logout_state", "succeeded")
            )
            remote = state.get("remote_outcome", "confirmed")
            if logout_state == "succeeded":
                state[account] = False
            return web.json_response(
                {
                    "id": f"logout-{account}",
                    "accountId": account,
                    "kind": "logout",
                    "state": logout_state,
                    "result": {
                        "localCommitted": logout_state == "succeeded",
                        "remoteOutcome": remote,
                    },
                },
                status=202,
            )
        if req.method in ("DELETE", "POST"):
            assert req.headers["Authorization"] == "Bearer synthetic-admin-token"
            calls.append(req.method)
        if req.method == "POST":
            account = (await req.json())["id"]
            assert account not in state
            state[account] = False
            if state.get("create_hook"):
                result = state["create_hook"](account)
                if result is not None:
                    return result
            return web.json_response({"id": account}, status=201)
        account = req.path.split("/")[-1]
        if req.method == "DELETE":
            assert await req.json() == {"confirmAccountId": account}
            if state.get("delete_hook"):
                result = state["delete_hook"](account)
                if result is not None:
                    return result
            del state[account]
            return web.json_response({"accountId": account, "removed": True, "filesRetained": True})
        if account in status_overrides:
            return web.Response(status=status_overrides[account])
        if account not in state:
            return web.Response(status=404)
        return web.json_response(
            {
                "id": account,
                "authenticated": state[account],
                "connection": "online" if state[account] else "disconnected",
                "ownUsername": "PRIVATE" if account == "a" else None,
            }
        )

    admin = tmp_path / "admin"
    admin.write_text("synthetic-admin-token")
    reader = tmp_path / "reader"
    reader.write_text("synthetic-read-token")
    bot = robot(await serve(handler), admin_token_file=str(admin), token_file=str(reader))
    bot["ca_cert"] = ca_cert
    instance, context = plugin([bot])
    instance.login_sessions.kv = MemoryKV()
    context._config = Config(platform=[bot], dashboard={"username": "admin"})
    context.sessions = instance.login_sessions
    live = {bot["id"]: SimpleNamespace(native_config=module("config").NativeConfig.from_dict(bot))}

    async def load(cfg):
        native = module("config").NativeConfig.from_dict(cfg)
        live[cfg["id"]] = SimpleNamespace(native_config=native)

    context.get_platform_inst = live.get
    context.platform_manager = SimpleNamespace(
        terminate_platform=AsyncMock(side_effect=lambda key: live.pop(key, None)),
        load_platform=AsyncMock(side_effect=load),
    )

    async def call(action, *, current="native-1", username="admin", **kwargs):
        return await web_login(
            context,
            "accounts",
            username=username,
            method="POST",
            data={"bot_id": current, "action": action, **kwargs},
        )

    context.logout_posts = logout_posts
    context.status_overrides = status_overrides
    return call, context, state, calls, live


async def test_account_panel_add_list_permissions(serve, tmp_path):
    call, ctx, state, calls, _ = await account_panel(serve, tmp_path)
    assert (await call("list", username="viewer"))[0] == 403
    assert (await call("add", label="客服", account_id="a", confirm=True))[0] == 400
    assert (await call("add", label="客服"))[0] == 400
    status, single = await call("list")
    assert status == 200 and len(single["accounts"]) == 1
    assert single["accounts"][0]["label"] == ""
    assert single["accounts"][0]["authenticated"] is False
    assert single["accounts"][0]["removable"] is False
    assert (await call("remove", account_id="a", confirm=True))[0] == 409
    assert not calls
    status, data = await call("add", label="客服", confirm=True)
    assert status == 200 and calls == ["POST"]
    assert len(data["accounts"]) == 2
    first, new = data["accounts"]
    assert first["label"] == "" and first["removable"] is True and first["authenticated"] is False
    assert new["label"] == "客服" and new["account_id"] in state and not new["current"]
    assert new["removable"] is True and new["authenticated"] is False
    assert "PRIVATE" not in str(data) and "token" not in str(data)
    assert data["created_account_id"] == new["account_id"]
    assert (await call("list"))[1] == {"accounts": data["accounts"]}
    assert (await call("add", label="客服", confirm=True))[0] == 409
    assert calls == ["POST"]
    assert ctx._config["platform"][0]["enable"]
    assert not ctx._config["platform"][1]["enable"]
    assert not ctx._config["platform"][1]["enable_private_reply"]


async def test_account_panel_shows_cached_profile_only_for_matching_slot(serve, tmp_path):
    call, _, _, calls, _ = await account_panel(serve, tmp_path)
    _, data = await call("add", label="客服", confirm=True)
    first, second = data["accounts"]
    assert first["nickname"] == "A1" and first["alias"] == "test-alias"
    assert first["avatar"].startswith("data:image/png;base64,")
    assert "PRIVATE" not in str(data)
    assert "nickname" not in second and "avatar" not in second
    assert calls == ["POST"]


async def test_account_panel_switch_remove_and_rollback(serve, tmp_path):
    call, ctx, state, calls, live = await account_panel(serve, tmp_path)
    _, data = await call("add", label="客服", confirm=True)
    target = data["accounts"][1]["account_id"]
    root, child = ctx._config["platform"]
    change = {"account_id": target, "confirm": True}
    assert (await call("switch", account_id="other", confirm=True))[0] == 409
    assert (await call("switch", logout="yes", **change))[0] == 400
    assert (await call("switch", logout=True, **change))[0] == 400
    assert (await call("switch", source_account_id="a", **change))[0] == 400
    state["a"] = True
    _, online_list = await call("list")
    assert online_list["accounts"][0]["authenticated"] is True
    assert online_list["accounts"][0]["online"] is True
    assert online_list["accounts"][0]["removable"] is False
    assert online_list["accounts"][1]["removable"] is True
    assert (await call("switch", **change))[0] == 409
    assert (await call("remove", account_id="a", confirm=True))[0] == 409
    assert (await call("switch", account_id="other", confirm=True, logout=True,
                       source_account_id="a"))[0] == 409
    assert "logout" not in calls
    state["logout_state"] = "needs_review"
    assert (await call("switch", logout=True, source_account_id="a", **change))[0] == 409
    assert root["enable"] and not child["enable"] and state["a"] is True
    state["logout_state"] = "succeeded"
    status, logged_out_switch = await call("switch", logout=True, source_account_id="a", **change)
    assert status == 200 and logged_out_switch == {"bot_id": child["id"], "remote_confirmed": True}
    assert state["a"] is False and not root["enable"] and child["enable"]
    assert (await call("switch", current=child["id"], account_id="a", confirm=True))[0] == 200
    ctx._config.save_config.side_effect = [OSError("PRIVATE"), None]
    status, error = await call("switch", **change)
    assert status == 503 and "PRIVATE" not in str(error)
    assert root["enable"] and not child["enable"] and list(live) == [root["id"]]
    ctx._config.save_config.side_effect = None
    status, switched = await call("switch", **change)
    assert status == 200 and switched["bot_id"] == child["id"]
    assert not root["enable"] and child["enable"] and list(live) == [child["id"]]
    assert live[child["id"]].native_config.account_id == target
    assert (await call("switch", current=child["id"], account_id="a", confirm=True))[0] == 200
    state[target] = True
    assert (await call("remove", **change))[0] == 409
    state[target] = False
    assert (await call("remove", **change))[0] == 200
    assert state == {"a": False, "logout_state": "succeeded"}
    assert ctx._config["platform"] == [root] and list(live) == [root["id"]]


async def test_account_panel_can_remove_initial_and_current_logged_out_account(serve, tmp_path):
    from test_connection_view import api

    call, ctx, state, calls, live = await account_panel(serve, tmp_path)
    root = ctx._config["platform"][0]
    cfg = module("config").NativeConfig.from_dict(root)
    legacy_key = f"native_accounts:{root['id']}:{module('connection_probe').identity_hash(cfg)}"
    await ctx.sessions.kv.put_kv_data(
        legacy_key,
        {
            "server": "dev",
            "entries": {root["id"]: {"account_id": "a", "label": "原账号", "state": "ready"}},
        },
    )
    _, data = await call("add", label="客服1", confirm=True)
    assert data["accounts"][0]["label"] == ""
    assert all(item["removable"] is True for item in data["accounts"])
    child = ctx._config["platform"][1]
    status, removed = await call("remove", account_id="a", confirm=True)
    assert status == 200
    assert removed["bot_id"] == child["id"]
    assert [item["account_id"] for item in removed["accounts"]] == [child["account_id"]]
    assert removed["accounts"][0]["removable"] is False
    assert "a" not in state
    assert ctx._config["platform"] == [child] and child["enable"] is True
    assert list(live) == [child["id"]]
    assert await api(ctx, "bots") == {"bots": [{"id": child["id"]}]}
    status, added = await call("add", current=child["id"], label="客服2", confirm=True)
    assert status == 200 and len(added["accounts"]) == 2
    assert await api(ctx, "bots") == {"bots": [{"id": child["id"]}]}


async def test_account_panel_switch_cancels_old_qr_and_hides_inactive_bot(serve, tmp_path):
    from test_connection_view import api

    call, ctx, _, calls, _ = await account_panel(serve, tmp_path)
    _, data = await call("add", label="客服", confirm=True)
    target = data["accounts"][1]["account_id"]
    bot = ctx._config["platform"][0]
    _, key, identity = ctx.sessions._config_key(bot)
    await ctx.sessions.kv.put_kv_data(
        key,
        {
            "schema_version": 1,
            "identity_hash": identity,
            "created_at": "now",
            "operation_id": "op-1",
            "state": "awaiting_scan",
            "idempotency_key": "first",
        },
    )
    status, result = await call("switch", account_id=target, confirm=True)
    assert status == 200 and calls == ["POST", "cancel"]
    assert await api(ctx, "bots") == {"bots": [{"id": result["bot_id"]}]}
    with pytest.raises(module("login_session").LoginError):
        await ctx.sessions.start(bot, retry=True)


async def test_account_panel_does_not_remove_shared_account(serve, tmp_path):
    call, ctx, _, calls, _ = await account_panel(serve, tmp_path)
    _, data = await call("add", label="客服", confirm=True)
    target = data["accounts"][1]["account_id"]
    ctx._config["platform"].append(dict(ctx._config["platform"][1], id="other"))
    assert (await call("remove", account_id=target, confirm=True))[0] == 409
    assert calls == ["POST"]


async def test_account_panel_recovers_created_slot_without_second_post(serve, tmp_path):
    call, ctx, _, calls, _ = await account_panel(serve, tmp_path)
    ctx._config.save_config.side_effect = [OSError("disk"), None]
    await call("add", label="客服", confirm=True)
    assert len(ctx._config["platform"]) == 1
    status, data = await call("add", label="客服", confirm=True)
    assert status == 200 and data["accounts"][1]["label"] == "客服"
    assert calls == ["POST"] and len(ctx._config["platform"]) == 2


async def test_account_panel_shared_check_normalizes_and_fails_closed(serve, tmp_path):
    call, ctx, state, calls, live = await account_panel(serve, tmp_path)
    _, added = await call("add", label="客服1", confirm=True)
    b_id = added["accounts"][1]["account_id"]
    _, added = await call("add", label="客服2", confirm=True)
    c_id = added["accounts"][2]["account_id"]
    root, b_bot, c_bot = ctx._config["platform"][:3]

    # Same server + trailing space in account_id must block switch & remove.
    dup = dict(b_bot, id="dup-space", enable=False, account_id=f"{b_id} ")
    ctx._config["platform"].append(dup)
    assert (await call("switch", account_id=b_id, confirm=True))[0] == 409
    assert (await call("remove", account_id=b_id, confirm=True))[0] == 409
    assert "DELETE" not in calls
    # Removing current account skips shared B and falls back to unshared C.
    status, removed = await call("remove", account_id="a", confirm=True)
    assert status == 200 and removed["bot_id"] == c_bot["id"]
    assert "a" not in state and list(live) == [c_bot["id"]]
    # When all remaining fallbacks are shared, removing C returns 409.
    dup_c = dict(c_bot, id="dup-c", enable=False, account_id=f" {c_id} ")
    ctx._config["platform"].append(dup_c)
    assert (await call("remove", current=c_bot["id"], account_id=c_id, confirm=True))[0] == 409
    ctx._config["platform"].remove(dup_c)
    ctx._config["platform"].remove(dup)

    # Same account_id on a different server must NOT block switch/remove.
    other_server = dict(b_bot, id="other-srv", server_url="http://other.invalid:8080", enable=False)
    ctx._config["platform"].append(other_server)
    assert (await call("switch", current=c_bot["id"], account_id=b_id, confirm=True))[0] == 200
    assert (await call("switch", current=b_bot["id"], account_id=c_id, confirm=True))[0] == 200

    # Unparseable config on an unknown/same server fails closed (409).
    broken_unknown = {"id": "broken", "type": "wechat_native", "enable": False, "server_url": ""}
    ctx._config["platform"].append(broken_unknown)
    assert (await call("remove", current=c_bot["id"], account_id=b_id, confirm=True))[0] == 409
    ctx._config["platform"].remove(broken_unknown)

    # Unparseable config proven to point to a different server must NOT block.
    broken_other = {
        "id": "broken-other",
        "type": "wechat_native",
        "enable": False,
        "server_url": "http://other.invalid:9090",
        "account_id": "",
    }
    ctx._config["platform"].append(broken_other)
    assert (await call("remove", current=c_bot["id"], account_id=b_id, confirm=True))[0] == 200
    ctx._config["platform"].remove(other_server)
    ctx._config["platform"].remove(broken_other)


async def test_account_panel_single_source_logout_and_explicit_logout(serve, tmp_path):
    call, ctx, state, _, _ = await account_panel(serve, tmp_path)
    _, added = await call("add", label="客服B", confirm=True)
    b_id = added["accounts"][1]["account_id"]
    _, added = await call("add", label="客服C", confirm=True)
    c_id = added["accounts"][2]["account_id"]

    # Both A and B logged in -> switch A->C aborts with 409 and sends zero logout calls.
    state["a"] = True
    state[b_id] = True
    status, _ = await call("switch", account_id=c_id, confirm=True, logout=True,
                           source_account_id="a")
    assert status == 409 and ctx.logout_posts == []

    # Modal opened when only A logged in, then B logs in before submit -> still 409, zero logouts.
    state[b_id] = False
    state[b_id] = True
    status, _ = await call("switch", account_id=c_id, confirm=True, logout=True,
                           source_account_id="a")
    assert status == 409 and ctx.logout_posts == []

    # Wrong source_account_id -> 409 and zero logouts.
    state[b_id] = False
    status, _ = await call("switch", account_id=c_id, confirm=True, logout=True,
                           source_account_id=b_id)
    assert status == 409 and ctx.logout_posts == []

    # Explicit logout of non-current authenticated B logs out only B.
    state[b_id] = True
    status, result = await call("logout", account_id=b_id, confirm=True)
    assert status == 200 and result["remote_confirmed"] is True
    assert state[b_id] is False and state["a"] is True
    assert ctx.logout_posts == [b_id]
    ctx.logout_posts.clear()

    # Now only A is logged in -> switch A->C logs out ONLY A (never B).
    status, switched = await call("switch", account_id=c_id, confirm=True, logout=True,
                                  source_account_id="a")
    assert status == 200 and switched == {"bot_id": ctx._config["platform"][2]["id"],
                                          "remote_confirmed": True}
    assert ctx.logout_posts == ["a"] and state["a"] is False and state[b_id] is False


async def test_logout_late_success_reconciles_without_second_post(serve, tmp_path):
    call, ctx, state, _, _ = await account_panel(serve, tmp_path)
    _, added = await call("add", label="客服B", confirm=True)
    b_id = added["accounts"][1]["account_id"]
    root, child = ctx._config["platform"]
    state["a"] = True
    state["logout_state:a"] = "queued"
    with pytest.raises(module("login_session").LoginError, match="处理中"):
        await ctx.sessions.logout(root)
    assert ctx.logout_posts == ["a"]
    # Native transitions to succeeded AFTER the first polling loop ended.
    state["logout_state:a"] = "succeeded"
    # Passive login status and list reconcile using original logout_id, no second POST.
    assert (await ctx.sessions.status(root))["state"] == "needs_login"
    assert (await ctx.sessions.start(root))["state"] == "needs_login"
    assert ctx.logout_posts == ["a"]
    # Both switch and remove succeed without resending logout.
    assert (await call("switch", account_id=b_id, confirm=True))[0] == 200
    assert (await call("remove", current=child["id"], account_id="a", confirm=True))[0] == 200
    assert ctx.logout_posts == ["a"]


async def test_logout_missing_id_stays_needs_review_and_reuses_key(serve, tmp_path):
    bot, state = await login_server(serve, tmp_path, authenticated=True, lost=True)
    manager = module("login_session").LoginSessionManager(state["kv"])
    with pytest.raises(module("login_session").LoginError):
        await manager.logout(bot)
    assert len(state["posts"]) == 1
    first_key = state["posts"][0]
    state["authenticated"] = False
    assert (await manager.status(bot))["state"] == "needs_review"
    assert (await manager.start(bot))["state"] == "needs_review"
    assert len(state["posts"]) == 1
    state["authenticated"] = True
    state["operation"] = operation("queued", kind="logout")
    state["logout_receipt"] = operation(
        "succeeded", kind="logout", result={"localCommitted": True, "remoteOutcome": "confirmed"}
    )
    assert await manager.logout(bot) == {"state": "logged_out", "remote_confirmed": True}
    assert state["posts"] == [first_key, first_key]


async def test_account_panel_reconcile_create_and_remove_interruptions(serve, tmp_path):
    call, ctx, state, calls, _ = await account_panel(serve, tmp_path)

    # 1. Create timeout where request never reached Native (404) -> reconcile cleans KV.
    def drop_create(account):
        del state[account]
        return web.Response(status=502)

    state["create_hook"] = drop_create
    assert (await call("add", label="未送达", confirm=True))[0] == 502
    state["create_hook"] = None
    _, data = await call("list")
    pending = [a for a in data["accounts"] if a["state"] == "creating"]
    assert len(pending) == 1 and pending[0]["removable"] is False
    lost_id = pending[0]["account_id"]
    status, reconciled = await call("reconcile", account_id=lost_id, confirm=True)
    assert status == 200 and [a["account_id"] for a in reconciled["accounts"]] == ["a"]

    # 2. Create timeout where response was lost (account exists on Native) -> adopt original ID.
    state["create_hook"] = lambda _account: web.Response(status=502)
    assert (await call("add", label="响应丢失", confirm=True))[0] == 502
    state["create_hook"] = None
    _, data = await call("list")
    pending = [a for a in data["accounts"] if a["state"] == "creating"]
    assert len(pending) == 1
    created_id = pending[0]["account_id"]
    assert created_id in state and len(ctx._config["platform"]) == 1
    status, reconciled = await call("reconcile", account_id=created_id, confirm=True)
    assert status == 200 and len(ctx._config["platform"]) == 2
    child = ctx._config["platform"][1]
    assert child["account_id"] == created_id and child["enable"] is False
    assert all(a["state"] == "ready" for a in reconciled["accounts"])

    # 3. Remove timeout where Native still has account (200) -> restore ready for retry.
    state["delete_hook"] = lambda _account: web.Response(status=502)
    assert (await call("remove", account_id=created_id, confirm=True))[0] == 502
    state["delete_hook"] = None
    _, data = await call("list")
    removing = [a for a in data["accounts"] if a["account_id"] == created_id][0]
    assert removing["state"] == "removing" and removing["removable"] is False
    # Reconcile with 403 preserves pending state.
    ctx.status_overrides[created_id] = 403
    assert (await call("reconcile", account_id=created_id, confirm=True))[0] == 403
    del ctx.status_overrides[created_id]
    # Reconcile with serverId mismatch preserves pending state.
    state["server_id"] = "other-server"
    assert (await call("reconcile", account_id=created_id, confirm=True))[0] == 409
    state["server_id"] = "dev"
    status, restored = await call("reconcile", account_id=created_id, confirm=True)
    assert status == 200
    assert all(a["state"] == "ready" for a in restored["accounts"])

    # 4. Native delete succeeded (404), local save_config failed -> memory restored,
    #    after simulated plugin restart reconcile completes local removal & KV cleanup.
    ctx._config.save_config.side_effect = [OSError("disk full"), None]
    assert (await call("remove", account_id=created_id, confirm=True))[0] == 503
    assert created_id not in state
    assert len(ctx._config["platform"]) == 2
    restarted_view = module("connection_view").ConnectionView(ctx, ctx.sessions)
    res = await restarted_view.account_panel.handle(
        {"bot_id": "native-1", "action": "reconcile", "account_id": created_id, "confirm": True}
    )
    assert [a["account_id"] for a in res["accounts"]] == ["a"]
    assert len(ctx._config["platform"]) == 1
    assert "DELETE" in calls


async def test_account_panel_remove_current_returns_fallback_bot_on_remove_error(serve, tmp_path):
    call, ctx, _, _, _ = await account_panel(serve, tmp_path)
    await call("add", label="客服1", confirm=True)
    child = ctx._config["platform"][1]
    view_mod = module("connection_view")
    view = view_mod.ConnectionView(ctx, ctx.sessions)

    async def fail_remove(group_key, legacy_key, group, target):
        raise module("native_client").NativeAPIError(502)

    view.account_panel._remove = fail_remove
    result = await view.account_panel.handle(
        {
            "bot_id": "native-1",
            "action": "remove",
            "account_id": "a",
            "confirm": True,
        }
    )
    assert result["bot_id"] == child["id"]
    assert "已切换至其他账号" in result["reason"]
    assert child["enable"] is True
    assert ctx._config["platform"][0]["enable"] is False


async def test_account_panel_optional_label_and_rename(serve, tmp_path):
    call, *_ = await account_panel(serve, tmp_path)
    status, data = await call("add", label="", confirm=True)
    assert status == 200
    target = data["accounts"][1]["account_id"]
    assert data["created_account_id"] == target
    for label in ('<img id="bad" src=x>', ""):
        status, _ = await call("rename", account_id=target, label=label, confirm=True)
        assert status == 200
        _, data = await call("list")
        assert data["accounts"][1]["label"] == label
    for label in ("x" * 33, "x\ny"):
        status, _ = await call("rename", account_id=target, label=label, confirm=True)
        assert status == 400
    assert (await call("rename", account_id="unknown", label="", confirm=True))[0] == 409

    root = data["accounts"][0]["account_id"]
    fields = {"account_id": root, "label": "原账号", "confirm": True}
    assert (await call("rename", username="viewer", **fields))[0] == 403
    assert (await call("rename", **fields))[0] == 200
    _, refreshed = await call("list")
    assert refreshed["accounts"][0]["label"] == "原账号"


async def test_switch_back_to_enabled_slot_checks_source_without_restart(serve, tmp_path):
    call, ctx, state, _, live = await account_panel(serve, tmp_path)
    _, added = await call("add", label="客服B", confirm=True)
    source = added["created_account_id"]
    state["a"] = False
    state[source] = True
    original = live["native-1"]
    args = {"account_id": "a", "confirm": True}
    assert (await call("switch", **args))[0] == 409
    assert (await call("switch", **args, logout=True, source_account_id="a"))[0] == 409
    assert ctx.logout_posts == []
    status, result = await call("switch", **args, logout=True, source_account_id=source)
    assert status == 200 and result == {"bot_id": "native-1", "remote_confirmed": True}
    assert ctx.logout_posts == [source]
    assert live["native-1"] is original


async def test_current_identity_only_reads_enabled_slot(serve, tmp_path):
    call, *_ = await account_panel(serve, tmp_path)
    await call("add", label="客服B", confirm=True)
    await call("rename", account_id="a", label="客服甲", confirm=True)
    status, result = await call("current")
    assert status == 200
    assert [(a["account_id"], a["label"]) for a in result["accounts"]] == [("a", "客服甲")]
    assert (await call("current", username="viewer"))[0] == 403


async def test_account_panel_private_ca_profile_add_and_switch(serve, tmp_path):
    import ssl
    from pathlib import Path

    tls = Path(__file__).parent / "fixtures" / "tls"
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tls / "server.crt", tls / "server.key")

    async def https(handler):
        return await serve(handler, ssl_context=server)

    ca = str(tls / "ca.pem")
    call, ctx, *_ = await account_panel(https, tmp_path, ca_cert=ca)
    status, current = await call("current")
    assert status == 200 and current["accounts"][0]["nickname"] == "A1"
    status, added = await call("add", label="客服B", confirm=True)
    assert status == 200
    child = ctx._config["platform"][1]
    assert child["ca_cert"] == ca
    status, result = await call("switch", account_id=added["created_account_id"], confirm=True)
    assert status == 200 and result["bot_id"] == child["id"]
