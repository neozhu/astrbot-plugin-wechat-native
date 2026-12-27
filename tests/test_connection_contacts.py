import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp import web
from conftest import module
from test_connection_recovery import MemoryKV, robot
from test_connection_view import plugin
from test_own_profile import profile_api


async def panel(serve, monkeypatch, handler, token=None, *, kv=None):
    kv = kv or MemoryKV()
    if not hasattr(kv, "url"):
        kv.url = await serve(handler)
    bot = robot(kv.url, admin_token_file=str(token or ""))
    instance, ctx = plugin([bot])
    adapter = Mock(native_config=module("config").NativeConfig.from_dict(bot), bot_self_id="me")
    adapter.meta.return_value.id = bot["id"]
    adapter.state.server_id = "server"
    adapter.state.friend_operation.return_value = None
    adapter.state.recent_label_set.return_value = None
    adapter.state.pending_label_actions.return_value = []
    adapter.friend_requests.mutation_lock = asyncio.Lock()
    adapter.actions.label_set_lock = asyncio.Lock()
    ctx.platform_manager = SimpleNamespace(platform_insts=[adapter])
    kv.platforms = ctx.platform_manager.platform_insts
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    kv.dashboard = ctx._config["dashboard"]
    return profile_api(ctx, "contacts"), kv


def identity(req):
    if req.path.endswith("/status"):
        return web.json_response(dict(serverId="server", version="4.16.0"))
    if req.path.endswith("/a"):
        return web.json_response(dict(id="a", ownUsername="me", authenticated=True))


async def test_directory_read_only_without_matching_live_adapter(serve, monkeypatch, tmp_path):
    token = tmp_path / "admin"
    token.write_text("admin")
    writes = []

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.method != "GET":
            writes.append(req.method)
        return web.json_response(dict(items=[]))

    call, kv = await panel(serve, monkeypatch, native, token)
    assert (await call("list"))[1]["editable"]
    kv.platforms[0].bot_self_id = "other"
    assert not (await call("list"))[1]["editable"]
    kv.platforms.clear()
    view = (await call("list"))[1]
    assert not view["editable"]
    assert (await call("remark", scope=view["scope"], target="u", value="B"))[0] == 403
    assert not writes


async def test_contact_directory(serve, monkeypatch):
    calls = []
    row = dict(
        id="u",
        username="u",
        relation="friend",
        displayName="阿明",
        labels=[dict(id=1, name="同事")],
        extra="secret",
        privacyVersion="secret",
    )

    async def native(req):
        calls.append(req.path)
        auth = identity(req)
        if auth is not None:
            return auth
        assert req.method == "GET"
        if req.path.endswith("/contacts"):
            assert req.query["search"] == "明"
            return web.json_response(dict(items=[row], nextCursor="next"))
        return web.json_response(row)

    call, _ = await panel(serve, monkeypatch, native)
    assert (await call("list", username="other"))[0] == 403
    assert (await call("list", account_id="other"))[0] == 400
    assert not calls
    status, data = await call("list", search="明")
    assert status == 200 and not data["editable"]
    assert data["items"][0]["labels"][0]["name"] == "同事"
    assert "secret" not in str(data)
    assert (await call("detail", scope="stale", target="u"))[0] == 409
    args = dict(scope=data["scope"], target="u")
    assert (await call("detail", **args))[1]["contact"]["displayName"] == "阿明"
    assert (await call("remark", **args, value="new"))[0] == 403
    row["accountId"] = "wrong"
    assert (await call("detail", **args))[0] == 409


async def test_versioned_edits_and_lost_receipt(serve, monkeypatch, tmp_path):
    from test_friend_requests import contact_operation

    writes = []
    row = dict(
        id="u",
        username="u",
        relation="friend",
        privacyVersion="v1",
        labels=[dict(id=1, name="同事")],
        starred=False,
        blocked=False,
    )

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.method == "GET":
            if req.path.endswith("/contacts"):
                return web.json_response(dict(items=[row]))
            return web.json_response(row)
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        assert "needs_review" in str(kv.data)
        body = await req.json()
        writes.append(body)
        if "remark" in body:
            return web.Response(status=503)
        return web.json_response(contact_operation("set_labels", peerId="u", labelIds=[1, 3]))

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    call, kv = await panel(serve, monkeypatch, native, token)
    data = (await call("list"))[1]
    args = dict(scope=data["scope"], target="u", revision=data["items"][0]["revision"])
    for _ in range(2):
        assert (await call("add_labels", **args, value=[3]))[1]["status"] == "accepted"
    assert writes == [dict(labelIds=[1, 3], expectedVersion="v1")]
    # A phone edit restored the original snapshot, including the same version.
    args["revision"] = (await call("list"))[1]["items"][0]["revision"]
    assert (await call("add_labels", **args, value=[3]))[1]["status"] == "accepted"
    assert writes == [dict(labelIds=[1, 3], expectedVersion="v1")] * 2
    row["privacyVersion"] = "v2"
    assert "刷新" in (await call("remark", **args, value="secret"))[1]["reason"]
    args["revision"] = (await call("list"))[1]["items"][0]["revision"]
    for _ in range(2):
        assert (await call("remark", **args, value="secret"))[1]["status"] == "needs_review"
    assert len(writes) == 3 and "secret" not in str(kv.data)


async def test_request_and_label_management(serve, monkeypatch, tmp_path):
    import time

    from test_friend_requests import contact_operation, pending

    writes = []
    item = pending("r1")

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts") and req.method == "GET":
            return web.json_response(dict(items=[]))
        if req.path.endswith("/search/contacts"):
            return web.json_response(
                dict(displayName="Alice", recipientRef="private", expiresAt=int(time.time()) + 60)
            )
        if req.method == "GET":
            if req.path.endswith("/contact-labels"):
                return web.json_response(dict(items=[dict(id=5, name="工作")]))
            if req.path.endswith("/contact-requests"):
                return web.json_response(dict(items=[item]))
            return web.json_response(item)
        writes.append(await req.json())
        if req.path.endswith("/accept"):
            return web.json_response(contact_operation("accept_request", requestId="r1"))
        if req.path.endswith("/contact-labels"):
            return web.json_response(
                contact_operation("create_label", label=dict(id=9, name="朋友"))
            )
        return web.json_response(contact_operation("send_request"))

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    call, kv = await panel(serve, monkeypatch, native, token)
    scope = (await call("list"))[1]["scope"]
    label = (await call("labels", scope=scope))[1]
    assert label["items"] == [dict(id=5, name="工作")]
    assert (await call("create_label", scope=scope, revision=label["revision"], value="朋友"))[1][
        "status"
    ] == "accepted"
    data = (await call("requests", scope=scope))[1]["items"][0]
    args = dict(scope=scope, target="r1", revision=data["revision"])
    item["history"] = [dict(direction="incoming", message="你好", serverId="private")]
    detail = (await call("request_detail", scope=scope, target="r1"))[1]
    assert detail["request"]["history"] == [dict(direction="incoming", message="你好")]
    assert detail["initialPrivacy"] and "private" not in str(detail)
    assert (await call("request_detail", scope=scope, target="other"))[0] == 409
    item["version"] = "stale"
    assert "刷新" in (await call("accept_request", **args))[1]["reason"]
    item["version"] = "new-version"
    assert (await call("accept_request", **args))[1]["status"] == "accepted"
    assert (await call("accept_request", **args, privacy={"hideTheirPosts": True}))[1][
        "status"
    ] == "accepted"
    assert "重新搜索" in (await call("send_request", scope=scope, target="expired"))[1]["reason"]
    found = (await call("search", scope=scope, value="alice"))[1]
    assert "private" not in str(found)
    kv.dashboard["username"] = "next"
    assert (await call("send_request", username="next", scope=scope, target=found["handle"]))[
        0
    ] == 409
    kv.dashboard["username"] = "admin"
    for _ in range(2):
        assert (await call("send_request", scope=scope, target=found["handle"], value="你好"))[1][
            "status"
        ] == "accepted"
    assert writes == [
        {"name": "朋友"},
        {"expectedVersion": "new-version"},
        {"recipientRef": "private", "message": "你好"},
    ]
    assert "你好" not in str(kv.data)


async def test_settings_and_destructive_operations(serve, monkeypatch, tmp_path):
    from test_friend_requests import contact_operation, pending

    changes = []
    privacy = dict(chatsOnly=False, hideMyPosts=True, hideTheirPosts=False)
    row = dict(
        id="u",
        username="u",
        relation="friend",
        privacyVersion="v",
        labels=[],
        starred=False,
        blocked=False,
        privacy=privacy,
    )
    request = pending("r1", direction="outgoing", actionable=False)

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.method == "GET":
            if req.path.endswith("/contacts"):
                return web.json_response(dict(items=[row]))
            if req.path.endswith("/contact-requests"):
                assert req.query["direction"] == "outgoing" and "actionable" not in req.query
                return web.json_response(dict(items=[request]))
            if req.path.endswith("/r1"):
                return web.json_response(request)
            return web.json_response(row)
        if req.method == "DELETE":
            changes.append(req.path)
            if req.path.endswith("/r1"):
                assert await req.json() == {"expectedVersion": "new-version"}
                return web.json_response(
                    contact_operation(
                        "delete_request", requestId="r1", remoteOutcome="not_applicable"
                    )
                )
            return web.json_response(contact_operation("remove_contact", peerId="u"))
        body = await req.json()
        changes.append(body)
        if "blocked" in body:
            return web.json_response(contact_operation("block", peerId="u", on=True))
        return web.json_response(
            contact_operation("update_privacy", peerId="u", privacy=body["privacy"])
        )

    token = tmp_path / "admin"
    token.write_text("admin")
    call, _ = await panel(serve, monkeypatch, native, token)
    data = (await call("list"))[1]
    scope = data["scope"]
    args = dict(scope=scope, target="u", revision=data["items"][0]["revision"])
    for action, value in [("blocked", True), ("privacy", {"hideTheirPosts": True})]:
        assert (await call(action, **args, value=value))[1]["status"] == "accepted"
    assert changes[1]["privacy"] == dict(privacy, hideTheirPosts=True)
    assert (await call("delete_contact", **args))[0] == 400
    assert (await call("delete_contact", **args, confirm=True))[1]["status"] == "accepted"
    data = (await call("requests", scope=scope, direction="outgoing"))[1]
    args = dict(scope=scope, target="r1", revision=data["items"][0]["revision"])
    assert "无法接受" in (await call("accept_request", **args))[1]["reason"]
    assert (await call("delete_request", **args, confirm=True))[1]["status"] == "accepted"
    assert len(changes) == 4


async def test_synced_state_releases_uncertain_edit(serve, tmp_path, monkeypatch):
    from test_friend_requests import contact_operation

    row = dict(
        id="u", username="u", relation="friend", privacyVersion="v", labels=[], remark="旧备注"
    )
    writes = []

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[row]))
        if req.method == "GET":
            return web.json_response(row)
        value = (await req.json())["remark"]
        writes.append(value)
        if len(writes) == 1:
            return web.Response(status=503)
        return web.json_response(contact_operation("update_remark", peerId="u", remark=value))

    token = tmp_path / "admin"
    token.write_text("admin")
    call, _ = await panel(serve, monkeypatch, native, token)
    data = (await call("list"))[1]
    scope = data["scope"]

    async def change(value):
        detail = (await call("detail", scope=scope, target="u"))[1]["contact"]
        return (
            await call("remark", scope=scope, target="u", value=value, revision=detail["revision"])
        )[1]

    assert (await change("新备注"))["status"] == "needs_review"
    assert (await change("另一备注"))["status"] == "needs_review"
    row.update(remark="新备注", privacyVersion="v2")
    assert (await change("另一备注"))["status"] == "accepted"
    assert writes == ["新备注", "另一备注"]


async def test_wecom_request_verifies_source_and_scope(serve, tmp_path, monkeypatch):
    import time

    from test_friend_requests import contact_operation, pending

    user, group = "staff@openim", "team@chatroom"
    present = False
    posts = []

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/search/contacts"):
            posts.append(await req.json())
            return web.json_response(
                dict(
                    source="wecom",
                    displayName="Ada",
                    recipientRef="ref",
                    expiresAt=int(time.time()) + 90,
                )
            )
        if req.path.endswith("/contact-requests"):
            posts.append(await req.json())
            return web.json_response(
                contact_operation("send_request", peerId=user, wecomOutcome="request_sent")
            )
        if req.path.endswith("/contact-requests/r1"):
            return web.json_response(pending("r1", peerId=user))
        if req.path.endswith("/contact-requests/r1/accept"):
            posts.append(await req.json())
            return web.json_response(contact_operation("accept_request", requestId="r1"))
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[]))
        if req.path.endswith(group):
            return web.json_response(dict(id=group, roomId=group, isInGroup=True))
        return web.json_response(
            dict(
                groupId=group,
                username=user,
                state="present" if present else "absent",
                member=dict(id=user, username=user),
            )
        )

    token = tmp_path / "admin"
    token.write_text("admin")
    call, _ = await panel(serve, monkeypatch, native, token)
    scope = (await call("list"))[1]["scope"]
    args = dict(scope=scope, value=user, group=group)
    assert "群" in (await call("search", **args))[1]["reason"]
    assert not posts
    present = True
    result = (await call("search", **args))[1]
    assert result["wecom"]
    args = dict(scope=scope, target=result["handle"])
    assert (await call("send_request", **args, privacy={"chatsOnly": True}))[0] == 400
    result = (await call("send_request", **args, privacy={"hideTheirPosts": True}))[1]
    assert result["status"] == "accepted" and result["relationship"] == "requested"
    request = (await call("request_detail", scope=scope, target="r1"))[1]["request"]
    assert request["wecom"]
    args = dict(scope=scope, target="r1", revision=request["revision"])
    assert (await call("accept_request", **args, privacy={"hideMyPosts": True}))[0] == 400
    result = (await call("accept_request", **args, privacy={"hideTheirPosts": True}))[1]
    assert result["status"] == "accepted"
    privacy = dict(chatsOnly=False, hideMyPosts=False, hideTheirPosts=True)
    assert posts == [
        dict(query=user, groupId=group),
        dict(recipientRef="ref", message="", privacy=privacy),
        dict(expectedVersion="new-version", privacy=privacy),
    ]


async def test_panel_conflict_partial_and_reconciliation(serve, tmp_path, monkeypatch):
    from test_friend_requests import contact_operation

    row = dict(id="u", username="u", relation="friend", privacyVersion="v", remark="A")
    writes, lookups = [], []

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[row]))
        if req.path.endswith("/operations/op-1"):
            lookups.append(1)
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
            return web.json_response({"error": {"code": "stale_contact_version"}}, status=409)
        if len(writes) == 2:
            return web.json_response(
                dict(contact_operation("update_remark", peerId="u"), state="partial")
            )
        if len(writes) == 3:
            return web.Response(status=503)
        return web.json_response(contact_operation("update_remark", peerId="u", remark=writes[-1]))

    token = tmp_path / "admin"
    token.write_text("admin")
    call, _ = await panel(serve, monkeypatch, native, token)

    async def edit(value):
        data = (await call("list"))[1]
        return (
            await call(
                "remark",
                target="u",
                scope=data["scope"],
                value=value,
                revision=data["items"][0]["revision"],
            )
        )[1]

    assert (await edit("B"))["status"] == "failed"
    row["privacyVersion"] = "v2"
    assert (await edit("B"))["status"] == "partial"
    row["privacyVersion"] = "v3"
    assert (await edit("C"))["status"] == "failed"
    assert lookups and writes == ["B", "B"]
    assert (await edit("C"))["status"] == "needs_review"
    assert (await edit("A"))["status"] == "needs_review"
    row["remark"] = "C"
    assert (await edit("C"))["status"] == "confirmed"
    row["remark"] = "A"
    assert (await edit("D"))["status"] == "accepted"
    assert writes == ["B", "B", "C", "D"]


async def test_new_view_allows_repeat_and_recovers_keyless_deletes(serve, tmp_path, monkeypatch):
    import time

    from test_friend_requests import contact_operation, pending

    tags, writes = [], []
    person = dict(id="u", username="u", relation="friend", privacyVersion="v", labels=[])
    request = pending("r1")
    lose = True

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts") and req.method == "GET":
            return web.json_response(dict(items=[person]))
        if req.path.endswith("/search/contacts"):
            return web.json_response(
                dict(displayName="u", recipientRef="ref", expiresAt=int(time.time()) + 90)
            )
        if req.method == "GET":
            if req.path.endswith("/contact-labels"):
                return web.json_response(dict(items=tags))
            if req.path.endswith("/r1"):
                if not request:
                    return web.json_response(
                        {"error": {"code": "contact_request_not_found"}}, status=404
                    )
                return web.json_response(request)
            return web.json_response(person)
        if req.path.endswith("/contact-labels"):
            tags.append(dict(id=5, name="VIP"))
            op = contact_operation("create_label", label=tags[0])
        elif req.path.endswith("/5"):
            tags.clear()
            op = contact_operation("delete_label", labelId=5)
        elif req.path.endswith("/u"):
            person.update(relation="non_contact")
            op = contact_operation("remove_contact", peerId="u")
        elif req.path.endswith("/r1"):
            request.clear()
            op = contact_operation("delete_request", requestId="r1", remoteOutcome="not_applicable")
        else:
            op = contact_operation("send_request")
        writes.append(op["result"]["action"])
        return web.Response(status=503) if lose else web.json_response(op)

    token = tmp_path / "admin"
    token.write_text("admin")
    call, _ = await panel(serve, monkeypatch, native, token)
    scope = (await call("list"))[1]["scope"]
    for i in range(3):
        lose = i == 0

        async def change(action, source, **kwargs):
            data = (
                await call(
                    source,
                    scope=scope,
                    **({"target": kwargs["target"]} if source != "labels" else {}),
                )
            )[1]
            rev = data.get("request", data.get("contact", data))["revision"]
            status = (await call(action, scope=scope, revision=rev, **kwargs))[1]["status"]
            assert status == ("confirmed" if lose else "accepted")

        await change("create_label", "labels", value="VIP")
        await change("delete_label", "labels", target=5, confirm=True)
        await change("delete_contact", "detail", target="u", confirm=True)
        person["relation"] = "friend"
        await change("delete_request", "request_detail", target="r1", confirm=True)
        request.update(pending("r1"))
        if not lose:
            handle = (await call("search", scope=scope, value="user"))[1]["handle"]
            for _ in range(2):
                assert (await call("send_request", scope=scope, target=handle, value="Hi"))[1][
                    "status"
                ] == "accepted"
    cycle = ["create_label", "delete_label", "remove_contact", "delete_request"]
    assert writes == cycle + (cycle + ["send_request"]) * 2


async def test_paging_and_native_fallbacks(serve, tmp_path, monkeypatch):
    from test_friend_requests import pending

    token = tmp_path / "admin"
    token.write_text("admin")
    label = dict(id=8, name="  X   Y " + "m" * 100)
    row = dict(id="u", username="u", relation="friend", privacyVersion="v", labels=[label])
    posts = []

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server", version="4.15.0"))
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts") and req.method == "GET":
            if req.query.get("search") == "bad":
                return web.json_response(dict(items={}))
            return web.json_response(dict(items=[row], nextCursor="raw"))
        if req.path.endswith("/contact-requests"):
            if req.query.get("limit") == "1":
                return web.json_response(dict(items=[], pendingIncomingCount=5))
            return web.json_response(dict(items=[pending("r1")], nextCursor="raw"))
        if req.path.endswith("/search/contacts"):
            query = (await req.json())["query"]
            if query == "empty":
                return web.json_response(dict(displayName=None))
            return web.json_response(
                {"error": {"code": query}}, status=404 if query == "not_found" else 409
            )
        if req.path.endswith("/contact-labels"):
            return web.Response(status=405)
        if "/avatars/" in req.path:
            return web.Response(body=b"bad")
        if req.method == "GET":
            return web.json_response(row)
        posts.append(req.path)
        return web.Response(status=403)

    call, _ = await panel(serve, monkeypatch, native, token)
    data = (await call("list"))[1]
    scope = data["scope"]
    assert data["items"][0]["labels"][0]["name"] == "X Y " + "m" * 76
    assert data["cursor"] != "raw"
    assert (await call("list", scope=scope, cursor=data["cursor"]))[1]["items"]
    assert (await call("list", scope=scope, cursor=data["cursor"], search="x"))[0] == 400
    assert (await call("requests", scope=scope, cursor=data["cursor"]))[0] == 400
    reqs = (await call("requests", scope=scope))[1]
    assert not reqs["initialPrivacy"]
    assert (await call("requests", scope=scope, direction="outgoing", cursor=reqs["cursor"]))[
        0
    ] == 400
    assert (await call("pending_count", scope=scope))[1]["pending"] == 5
    assert (await call("list", scope=scope, actor="other"))[0] == 400
    assert (await call("list", scope=scope, search="bad"))[1]["reason"]
    for query in ("not_found", "contact_discovery_rejected", "empty", "wecom_context_required"):
        result = (await call("search", scope=scope, value=query))[1]
        assert ("群" if query.startswith("wecom") else "未找到") in result["reason"]
    assert "版本" in (await call("labels", scope=scope))[1]["reason"]
    assert "头像" in (await call("avatar", scope=scope, target="u"))[1]["reason"]
    row["labelsTruncated"] = True
    item = (await call("detail", scope=scope, target="u"))[1]["contact"]
    assert "labels" not in item
    assert (
        await call("add_labels", scope=scope, target="u", revision=item["revision"], value=[1])
    )[1]["reason"]
    assert not posts


async def test_delayed_catalog_and_contact_deletion_reconciliation(serve, tmp_path, monkeypatch):
    from test_friend_requests import contact_operation

    token = tmp_path / "admin"
    token.write_text("admin")
    tags, writes = [], []
    person = dict(id="u", username="u", relation="friend", privacyVersion="v", labels=[])

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.method == "GET":
            if req.path.endswith("/contact-labels"):
                return web.json_response(dict(items=tags))
            if req.path.endswith("/contacts"):
                return web.json_response(dict(items=[person]))
            return web.json_response(person)
        writes.append(req.method)
        if len(writes) <= 2:
            return web.Response(status=503)
        if req.method == "POST":
            return web.json_response(
                contact_operation("create_label", label={"id": 9, "name": "客户"})
            )
        return web.json_response(contact_operation("remove_contact", peerId="u"))

    call, kv = await panel(serve, monkeypatch, native, token)
    scope = (await call("list"))[1]["scope"]

    async def create():
        data = (await call("labels", scope=scope))[1]
        return (await call("create_label", scope=scope, revision=data["revision"], value="客户"))[
            1
        ]["status"]

    async def remove():
        data = (await call("detail", scope=scope, target="u"))[1]["contact"]
        return (
            await call(
                "delete_contact", scope=scope, revision=data["revision"], target="u", confirm=True
            )
        )[1]["status"]

    assert await create() == "needs_review"
    assert await remove() == "needs_review"
    assert await create() == "needs_review"
    assert await remove() == "needs_review"
    assert writes == ["POST", "DELETE"] and "客户" not in str(kv.data)
    tags.append(dict(id=1, name="客户"))
    person["relation"] = "non_contact"
    call, _ = await panel(serve, monkeypatch, native, token, kv=kv)
    await call("labels", scope=scope)
    await call("list", scope=scope, relation="all")
    tags.clear()
    person["relation"] = "friend"
    assert await create() == "accepted"
    assert await remove() == "accepted"
    assert writes == ["POST", "DELETE"] * 2


@pytest.mark.parametrize("expired", [False, True])
async def test_sync_checks_projection_and_follows_original_operation(serve, monkeypatch, expired):
    submitted = []
    state = "queued"
    payload = dict(
        coverage="known_identity",
        contactId="u",
        profileProjection="partial",
        failedItems=1,
        recordCount=0,
    )

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[]))
        if req.path.endswith("/contacts/u"):
            return web.json_response(dict(username="u", id="u", relation="friend"))
        if req.method == "POST":
            submitted.append(1)
        else:
            assert req.path.endswith("/operations/sync-id")
            if state == "queued":
                return web.Response(status=503)
            if expired:
                return web.Response(status=404)
        op_id = "sync-id" if len(submitted) == 1 else "new-sync-id"
        return web.json_response(
            dict(accountId="a", id=op_id, kind="metadata", state=state, result=payload)
        )

    call, _ = await panel(serve, monkeypatch, native)
    args = dict(target="u", scope=(await call("list"))[1]["scope"])
    assert (await call("sync", **args))[1]["reason"]
    assert (await call("sync", **args))[1]["reason"]
    assert len(submitted) == 1
    state = "succeeded"
    if not expired:
        assert "contact" not in (await call("sync", **args))[1]
        assert len(submitted) == 1
    payload.update(profileProjection="complete", failedItems=0, recordCount=1)
    assert (await call("sync", **args))[1]["contact"]["username"] == "u"
    assert len(submitted) == 2


async def test_label_replay_uses_original_name(serve, monkeypatch, tmp_path):
    from test_friend_requests import contact_operation

    token = tmp_path / "admin"
    token.write_text("admin")
    tag = dict(id=9, name="A")
    writes = []

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[]))
        if req.path.endswith("/contact-labels"):
            return web.json_response(dict(items=[tag]))
        if req.path.endswith("/operations/op-1"):
            return web.json_response(contact_operation("rename_label", label=tag))
        writes.append((await req.json())["name"])
        tag["name"] = writes[-1]
        op = contact_operation("rename_label", label=tag)
        if len(writes) == 1:
            op["state"] = "needs_review"
        return web.json_response(op)

    call, _ = await panel(serve, monkeypatch, native, token)
    scope = (await call("list"))[1]["scope"]

    async def rename(value):
        rev = (await call("labels", scope=scope))[1]["revision"]
        return (await call("rename_label", scope=scope, revision=rev, target=9, value=value))[1][
            "status"
        ]

    assert await rename("B") == "needs_review"
    assert await rename("C") == "reviewed"
    assert await rename("C") == "accepted"
    assert writes == ["B", "C"]


async def test_visible_avatar_refreshes_only_missing_cache(serve, monkeypatch):
    from test_native_client import VALID_PNG

    posts, polls = [], []

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[]))
        if req.method == "POST":
            posts.append(req.path)
            if req.path.endswith("/avatars/slow/refresh"):
                return web.Response(status=503)
            return web.json_response(
                dict(accountId="a", id="op1", kind="metadata", state="queued"), status=202
            )
        if req.path.endswith("/operations/op1"):
            polls.append(req.path)
            return web.json_response(
                dict(
                    accountId="a",
                    id="op1",
                    kind="metadata",
                    state="succeeded",
                    result=dict(
                        profileProjection="complete",
                        recordCount=1,
                        representation="advertised_small",
                    ),
                )
            )
        if req.path.endswith("/avatars/denied"):
            return web.json_response({"error": {"code": "insufficient_scope"}}, status=403)
        if req.path.endswith("/avatars/slow") or (
            req.path.endswith("/avatars/missing") and not polls
        ):
            return web.json_response({"error": {"code": "media_not_cached"}}, status=404)
        return web.Response(body=VALID_PNG, content_type="image/png")

    call, _ = await panel(serve, monkeypatch, native)
    scope = (await call("list"))[1]["scope"]
    result = (await call("avatars", scope=scope, targets=["hit", "missing", "denied"]))[1]
    assert [bool(img) for img in result["images"]] == [True, True, False]
    assert "media" in result["reasons"][2]
    assert posts == ["/v1/accounts/a/avatars/missing/refresh"]
    assert polls == ["/v1/accounts/a/operations/op1"]
    for _ in range(2):
        result = (await call("avatars", scope=scope, targets=["slow", "hit"]))[1]
        assert [bool(img) for img in result["images"]] == [False, True]
    assert posts.count("/v1/accounts/a/avatars/slow/refresh") == 1


async def test_contact_avatar_batch_one_identity_check_and_closed_client(serve, monkeypatch):
    from test_native_client import VALID_PNG

    paths = []

    async def native(req):
        paths.append(req.path)
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[]))
        if req.path.endswith("/avatars/b"):
            return web.Response(status=404)
        return web.Response(body=VALID_PNG, content_type="image/png")

    call, kv = await panel(serve, monkeypatch, native)
    scope = (await call("list"))[1]["scope"]
    paths.clear()
    result = (await call("avatars", scope=scope, targets=["a1", "b", "c"]))[1]
    assert len(paths) == 5
    assert [bool(item) for item in result["images"]] == [True, False, True]
    assert (await call("avatars", scope=scope, targets=["a1", "b", "c", "d"]))[0] == 400
    native_api = module("native_client")
    async with native_api.NativeClient(kv.url, "a", "token") as client:
        pass
    with pytest.raises(native_api.NativeAPIError):
        await client.contact_avatar("a1")


async def test_labels_survive_stale_adapter_closed_state_and_bad_kv(serve, monkeypatch, tmp_path):
    token = tmp_path / "admin"
    token.write_text("admin")

    async def native(req):
        auth = identity(req)
        if auth is not None:
            return auth
        if req.path.endswith("/contacts"):
            return web.json_response(dict(items=[]))
        if req.path.endswith("/contact-labels"):
            return web.json_response(dict(items=[dict(id=5, name="客户")]))
        return web.Response(status=404)

    call, kv = await panel(serve, monkeypatch, native, token)
    scope = (await call("list"))[1]["scope"]
    bot_id = kv.platforms[0].meta.return_value.id
    cfg = kv.platforms[0].native_config

    for stale in (
        SimpleNamespace(
            native_config=cfg,
            bot_self_id="me",
            state=SimpleNamespace(server_id="server"),
            actions=SimpleNamespace(label_set_lock=asyncio.Lock()),
            friend_requests=SimpleNamespace(mutation_lock=asyncio.Lock()),
            meta=lambda: SimpleNamespace(id=bot_id),
        ),
        SimpleNamespace(
            native_config=cfg,
            bot_self_id="me",
            state=SimpleNamespace(
                server_id="server",
                pending_label_actions=lambda _: [],
                recent_label_set=lambda *_: None,
                friend_operation=lambda *_: None,
            ),
            actions=SimpleNamespace(label_set_lock=asyncio.Lock()),
            friend_requests=SimpleNamespace(),
            meta=lambda: SimpleNamespace(id=bot_id),
        ),
    ):
        kv.platforms[0] = stale
        status, data = await call("labels", scope=scope)
        assert status == 200 and not data["editable"]
        assert data["items"] == [dict(id=5, name="客户")]
        for write_action in ("create_label", "remark"):
            write_status, write_data = await call(
                write_action, scope=scope, target="u", revision=data["revision"], value="x"
            )
            assert write_status == 403 and "重启" in write_data["reason"]

    kv.platforms[0] = SimpleNamespace(
        native_config=cfg,
        bot_self_id="me",
        _state_closed=True,
        state=SimpleNamespace(
            server_id="server",
            pending_label_actions=lambda _: [],
            recent_label_set=lambda *_: None,
            friend_operation=lambda *_: None,
        ),
        actions=SimpleNamespace(label_set_lock=asyncio.Lock()),
        friend_requests=SimpleNamespace(mutation_lock=asyncio.Lock()),
        meta=lambda: SimpleNamespace(id=bot_id),
    )
    status, data = await call("labels", scope=scope)
    assert status == 200 and not data["editable"]
    assert data["items"] == [dict(id=5, name="客户")]

    kv.platforms[0]._state_closed = False
    for bad in (
        ["not-a-dict"],
        {"bad": "not-a-dict", "missing": {"status": "needs_review"}},
    ):
        kv.data["contact-labels:" + scope] = bad
        status, data = await call("labels", scope=scope)
        assert status == 200 and data["editable"]
        assert data["items"] == [dict(id=5, name="客户")]
