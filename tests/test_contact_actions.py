import json

import pytest
from aiohttp import web
from conftest import module
from test_friend_requests import contact_operation
from test_history_tools import tool_event


@pytest.mark.parametrize(
    "method,args,fields,action,receipt",
    [
        (
            "set_contact_remark",
            ["设计师"],
            {"remark": "设计师"},
            "update_remark",
            {"remark": "设计师"},
        ),
        ("set_contact_remark", [""], {"remark": None}, "update_remark", {"remark": None}),
        ("set_contact_starred", [True], {"starred": True}, "star", {"on": True}),
        (
            "update_contact_labels",
            ["add", [7]],
            {"labelIds": [3, 7]},
            "set_labels",
            {"labelIds": [3, 7]},
        ),
        (
            "update_contact_labels",
            ["remove", [3]],
            {"labelIds": []},
            "set_labels",
            {"labelIds": []},
        ),
    ],
)
async def test_friend_edits_preserve_scope_and_do_not_replay(
    serve, tmp_path, method, args, fields, action, receipt
):
    token = tmp_path / "admin"
    token.write_text("admin-token")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    edits = []

    async def native(req):
        assert req.path.endswith("/contacts/person")
        if req.method == "GET":
            return web.json_response(
                dict(
                    id="person",
                    username="person",
                    relation="friend",
                    labels=[dict(id=3, name="old")],
                    privacyVersion="v",
                    starred=False,
                    remark="old",
                )
            )
        assert req.headers["Authorization"] == "Bearer admin-token"
        edits.append(await req.json())
        return web.json_response(contact_operation(action, peerId="person", **receipt))

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native) + "/v1"
        adapter.client.native_version = (4, 16, 0)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        run = getattr(plugin, "wechat_" + method)
        event.role = "member"
        assert json.loads(await run(event, "person", *args))["status"] == "permission_denied"
        event.role = "admin"
        for _ in range(2):
            assert json.loads(await run(event, "person", *args))["ok"]
        assert edits == [dict(expectedVersion="v", **fields)]
    finally:
        await adapter.terminate()


async def test_contacts_filters_and_request_detail(serve, tmp_path):
    from test_friend_requests import pending

    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)

    async def native(req):
        if req.path.endswith("/contacts"):
            rows = [
                dict(
                    username=user,
                    id=user,
                    relation="friend",
                    starred=user == "y",
                    labels=[] if user == "y" else [dict(id=4, name="old")],
                )
                for user in ("x", "y")
            ]
            return web.json_response(dict(items=rows, nextCursor="p2"))
        outgoing = pending("r", direction="outgoing", actionable=False, version="private")
        if req.path.endswith("/contact-requests"):
            assert req.query["direction"] == "outgoing" and "actionable" not in req.query
            return web.json_response(dict(items=[outgoing]))
        assert req.path.endswith("/contact-requests/r")
        return web.json_response(outgoing)

    try:
        adapter.client.api_url = await serve(native) + "/v1"
        for category, wanted in [("starred", "y"), ("4", "x"), ("untagged", "y")]:
            data = json.loads(await plugin.wechat_list_contacts(event, category=category))
            assert [r["username"] for r in data["items"]] == [wanted]
            assert data["nextCursor"] == "p2"
        data = json.loads(await plugin.wechat_list_friend_requests(event, direction="outgoing"))
        assert data["items"][0]["requestId"] == "r"
        assert data["items"][0]["isContact"] is False
        detail = json.loads(await plugin.wechat_get_friend_request(event, "r"))
        assert detail["direction"] == "outgoing" and not detail["actionable"]
        assert detail["isContact"] is False
        assert "private" not in str(detail)
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("increment_first", [True, False])
async def test_label_tools_share_pending_receipt_and_recovery(serve, tmp_path, increment_first):
    from test_adapter import native_event

    token = tmp_path / "admin"
    token.write_text("admin-token")
    adapter, event, msg = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    writes, lookups = [], []

    async def native(req):
        if req.path.endswith("/operations/op-1"):
            lookups.append(1)
            if len(lookups) >= 3:
                return web.json_response(
                    contact_operation("set_labels", peerId="person", labelIds=[1])
                )
            return web.Response(status=503)
        if req.path.endswith("/contacts/person"):
            if req.method == "GET":
                return web.json_response(
                    dict(
                        id="person",
                        username="person",
                        relation="friend",
                        labels=[],
                        privacyVersion="v",
                    )
                )
            writes.append((await req.json(), req.headers.get("Idempotency-Key")))
            return web.json_response(
                dict(
                    contact_operation("set_labels", peerId="person", labelIds=[1]),
                    state="needs_review",
                )
            )
        if req.path.endswith("/contacts/user"):
            return web.json_response(dict(id="user", username="user"))
        return web.json_response(msg)

    async def submit(current, increment, label):
        if increment:
            return json.loads(
                await plugin.wechat_update_contact_labels(current, "person", "add", [label])
            )
        return json.loads(await plugin.wechat_set_contact_labels(current, "person", [label]))

    try:
        adapter.client.native_version = (4, 1, 0)
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native) + "/v1"
        assert (await submit(event, increment_first, 1))["status"] == "needs_review"
        await adapter.actions.recover()
        assert lookups and writes[0][1]
        msg.update(id="m2", serverId="902")
        await adapter.process_native_event(native_event(msg, "2"))
        second = adapter._events["m2"]
        second.role = "admin"
        assert (await submit(second, not increment_first, 2))["status"] == "needs_review"
        resolved = await submit(second, not increment_first, 2)
        assert not resolved["ok"] and "未提交" in resolved["message"]
        assert len(writes) == 1
        second.role = "member"
        denied = json.loads(await plugin.wechat_update_contact_labels(second, "person", "bad", []))
        assert (
            denied["status"] == "permission_denied" and denied["action"] == "update_contact_labels"
        )
    finally:
        await adapter.terminate()


async def test_label_catalog_recovery_is_account_wide(serve, tmp_path):
    import hashlib

    token = tmp_path / "admin"
    token.write_text("admin")
    adapter, event, msg = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    tag = {"id": 7, "name": "A"}
    writes = []

    async def native(req):
        if req.path.endswith("/contact-labels"):
            return web.json_response(dict(items=[tag]))
        if req.method == "PATCH":
            writes.append(await req.json())
            return web.json_response(
                contact_operation("rename_label", label={"id": 7, "name": "C"})
            )
        return web.json_response(msg)

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native) + "/v1"
        target, fields = module("friend_requests").label_edit(
            "rename_label", label_id=7, name="B  B"
        )
        digest = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
        assert adapter.state.claim_action(
            "a", "admin2", "m0", "rename_label", "k", digest, target, None, adapter.bot_self_id, 1
        )

        async def rename():
            return json.loads(await plugin.wechat_manage_contact_label(event, "rename", "C", 7))

        assert (await rename())["status"] == "needs_review"
        assert not writes
        tag["name"] = "B  B"
        await adapter.actions.recover()
        assert adapter.state.action_intent("a", "admin2", "m0")["status"] == "success"
        assert (await rename())["status"] == "success"
        assert writes == [dict(name="C")]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("panel_first", [True, False])
@pytest.mark.parametrize(
    "field",
    ["remark", "labelIds", "accept_request", "send_request", "create_label", "rename_label"],
)
async def test_panel_and_tool_do_not_bypass_uncertain_edits(
    serve, tmp_path, monkeypatch, panel_first, field
):
    import time
    from types import SimpleNamespace

    from astrbot.core.star.star import star_map
    from test_adapter import message
    from test_connection_recovery import MemoryKV, robot
    from test_connection_view import plugin
    from test_friend_requests import pending
    from test_own_profile import profile_api

    token = tmp_path / "admin"
    token.write_text("admin")
    edits = []
    tag = {"id": 7, "name": "A"}

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(version="4.16.0", serverId="native"))
        if req.path.endswith("/a"):
            return web.json_response(dict(id="a", ownUsername="bot", authenticated=True))
        if req.path.endswith("/messages/m1"):
            return web.json_response(message())
        if req.path.endswith("/contacts/user"):
            return web.json_response(dict(username="user", id="user"))
        if req.path.endswith("/contact-labels") and req.method == "GET":
            return web.json_response(dict(items=[tag]))
        if req.path.endswith("/contact-requests/r"):
            return web.json_response(pending("r"))
        if req.path.endswith("/by-idempotency-key"):
            return web.Response(status=503)
        if req.path.endswith("/search/contacts"):
            return web.json_response(
                dict(displayName="Alex", recipientRef="ref", expiresAt=int(time.time()) + 120)
            )
        row = dict(
            id="u", username="u", relation="friend", labels=[], privacyVersion="v", remark="A"
        )
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[row]))
        if req.method == "GET":
            return web.json_response(row)
        edits.append(await req.json())
        return web.Response(status=503)

    url = await serve(native)
    adapter, event, msg = await tool_event(
        serve,
        tmp_path,
        id="native-1",
        server_url=url,
        enable_friend_requests=True,
        admin_token_file=str(token),
    )
    adapter.state.bind_server("native")
    adapter.client.native_version = (4, 16, 0)
    event.role = "admin"
    kv = MemoryKV()
    instance, ctx = plugin([robot(url, admin_token_file=str(token))])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    monkeypatch.setattr(star_map[type(instance).__module__], "star_cls", instance)
    monkeypatch.setattr(star_map[type(instance).__module__], "activated", True)
    ctx.platform_manager = SimpleNamespace(platform_insts=[adapter])
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "contacts")

    async def dashboard():
        data = (await call("list"))[1]
        scope = data["scope"]
        if field == "accept_request":
            entry = (await call("request_detail", scope=scope, target="r"))[1]["request"]
            return (await call(field, scope=scope, target="r", revision=entry["revision"]))[1]
        if field == "send_request":
            found = (await call("search", scope=scope, value="alex"))[1]
            return (await call(field, scope=scope, target=found["handle"]))[1]
        if field == "rename_label":
            rev = (await call("labels", scope=scope))[1]["revision"]
            return (
                await call(
                    field,
                    scope=scope,
                    target=7,
                    value="C" if tag["name"] != "A" else "B  B",
                    revision=rev,
                )
            )[1]
        if field == "create_label":
            rev = (await call("labels", scope=scope))[1]["revision"]
            return (await call(field, scope=scope, value="客户", revision=rev))[1]
        return (
            await call(
                "remark" if field == "remark" else "add_labels",
                scope=data["scope"],
                target="u",
                value="B" if field == "remark" else [1],
                revision=data["items"][0]["revision"],
            )
        )[1]

    async def tool():
        if field == "rename_label":
            return json.loads(
                await instance.wechat_manage_contact_label(event, "rename", "B  B", 7)
            )
        if field == "create_label":
            return json.loads(await instance.wechat_manage_contact_label(event, "create", "客户"))
        if field == "accept_request":
            return json.loads(await instance.wechat_accept_friend_request(event, "r"))
        if field == "send_request":
            await instance.wechat_search_contact(event, "alex")
            return json.loads(await instance.wechat_send_friend_request(event, "ref"))
        if field == "remark":
            return json.loads(await instance.wechat_set_contact_remark(event, "u", "B"))
        return json.loads(await instance.wechat_update_contact_labels(event, "u", "add", [1]))

    try:
        for run in (dashboard, tool) if panel_first else (tool, dashboard):
            assert (await run())["status"] == "needs_review"
        assert len(edits) == 1
        if field == "rename_label":
            tag["name"] = "B B"
            await dashboard()
            assert len(edits) == 1
            tag["name"] = "B  B"
            await dashboard()
            assert [edit["name"] for edit in edits] == ["B  B", "C"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("outcome", ["stale", "rejected", "timeout", "unknown", "partial"])
async def test_tool_reconciles_before_comparing_new_value(serve, tmp_path, outcome):
    token = tmp_path / "admin"
    token.write_text("admin-token")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    event.role = "admin"
    row = dict(id="u", username="u", relation="friend", privacyVersion="v", remark="A")
    writes, queries = [], []

    async def native(req):
        if req.path.endswith("/operations/op-1"):
            queries.append(req.path)
            return web.json_response(
                dict(
                    contact_operation("update_remark", peerId="u", remoteOutcome="rejected"),
                    state="failed",
                )
            )
        if req.method == "GET":
            return web.json_response(row)
        writes.append((await req.json())["remark"])
        if len(writes) == 1:
            if outcome == "stale":
                return web.json_response({"error": {"code": "stale_contact_version"}}, status=409)
            if outcome == "unknown":
                return web.Response(status=503)
            if outcome == "timeout":
                return web.json_response(
                    dict(contact_operation("update_remark", peerId="u"), state="needs_review")
                )
            return web.json_response(
                dict(
                    contact_operation(
                        "update_remark", peerId="u", remark="B", remoteOutcome=outcome
                    ),
                    state="failed" if outcome == "rejected" else "partial",
                )
            )
        return web.json_response(contact_operation("update_remark", peerId="u", remark=writes[-1]))

    async def edit(value):
        data = json.loads(await plugin.wechat_set_contact_remark(event, "u", value))
        assert data["action"] == "remark"
        return data["status"]

    try:
        adapter.client.native_version = (4, 16, 0)
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native) + "/v1"
        assert (await edit("B")) == {
            "stale": "failed",
            "rejected": "failed",
            "partial": "partial",
        }.get(outcome, "needs_review")
        row["privacyVersion"] = "v2"
        if outcome in ("stale", "rejected"):
            assert await edit("B") == "success"
            assert await edit("B") == "success"
            assert writes == ["B", "B"]
        if outcome == "unknown":
            assert await edit("A") == "needs_review"
            row["remark"] = "B"
            assert await edit("B") == "success"
        if outcome in ("timeout", "partial"):
            assert await edit("C") != "success"
            assert queries and writes == ["B"]
        assert await edit("C") == "success"
        assert writes == (["B", "B", "C"] if outcome in ("stale", "rejected") else ["B", "C"])
        assert (
            json.loads(await plugin.wechat_set_contact_starred(event, "u", True))["status"]
            == "not_available"
        )
    finally:
        await adapter.terminate()
