from aiohttp import web
from test_connection_recovery import robot
from test_connection_view import plugin
from test_own_profile import profile_api

ROOM = "room@chatroom"
GROUP = dict(
    id=ROOM,
    roomId=ROOM,
    name="开发群",
    ownerId="owner",
    administratorIds=["me"],
    isInGroup=True,
    savedToContacts=False,
)


async def test_admin_directory(serve, monkeypatch):
    from test_connection_recovery import MemoryKV

    calls = []
    kv = MemoryKV()

    async def native(req):
        calls.append(req.path)
        assert req.method == "GET"
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[dict(GROUP, extra="private")]))
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        return web.json_response(dict(id="a", ownUsername="me", authenticated=True))

    instance, ctx = plugin([robot(await serve(native), allowed_groups=["other@chatroom"])])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    assert (await call("list", username="visitor"))[0] == 403
    assert (await call("list", account_id="other"))[0] == 400
    assert not calls
    status, data = await call("list")
    assert status == 200
    (item,) = data["items"]
    assert item["role"] == "管理员" and item["rule"] == "白名单外"
    assert "private" not in str(data) and not data["editable"]
    ctx._config["platform"][0]["enable"] = False
    assert (await call("list"))[0] == 404


async def test_panel_edits_recheck_role_and_do_not_resubmit(serve, tmp_path, monkeypatch):
    from test_connection_recovery import MemoryKV

    group = dict(GROUP)
    writes = []
    kv = MemoryKV()

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        if req.path.endswith("/a"):
            return web.json_response(dict(id="a", ownUsername="me", authenticated=True))
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[group]))
        if req.method == "GET":
            if req.path.endswith("/members"):
                return web.json_response(dict(items=[dict(id="u", username="u", groupId="bad")]))
            return web.json_response(group)
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        writes.append(await req.json())
        assert req.headers["Idempotency-Key"] in str(kv.data)
        return web.Response(status=503)

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    instance, ctx = plugin([robot(await serve(native), admin_token_file=str(token))])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    scope = (await call("list"))[1]["scope"]
    params = dict(scope=scope, room=ROOM)
    status, data = await call("detail", **params)
    assert status == 200 and data["group"]["name"] == "开发群"
    assert (await call("members", **params))[0] == 409
    edit = dict(**params, revision=data["revision"], value="新群名")
    group["administratorIds"] = []
    assert (await call("name", **edit))[0] in (403, 409)
    assert not writes
    group["administratorIds"] = ["me"]
    for _ in range(2):
        assert (await call("name", **edit))[1]["status"] == "needs_review"
    assert writes == [{"name": "新群名"}]
    assert "新群名" not in str(kv.data)


async def test_group_operation_receipts(serve, tmp_path, monkeypatch):
    from test_connection_recovery import MemoryKV

    kv = MemoryKV()
    writes = []
    account = dict(id="a", ownUsername="me", authenticated=True)
    member_outcome = "accepted"

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        if req.path.endswith("/a"):
            return web.json_response(account)
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[GROUP], nextCursor="p2"))
        if req.path.endswith("/contacts/u") or req.path.endswith("/members/u"):
            return web.json_response(dict(id="u", username="u", relation="friend"))
        if req.path.endswith("/operations/op"):
            return web.json_response(
                dict(
                    id="op",
                    accountId="a",
                    kind="group_mutation",
                    state="succeeded",
                    result=dict(
                        action=writes[-1],
                        groupId=ROOM,
                        targetId=ROOM,
                        remoteOutcome="accepted",
                        members=[{"username": "u"}],
                        unconfirmedMembers=[],
                        memberOutcome=member_outcome,
                    ),
                )
            )
        if req.method == "GET":
            return web.json_response(GROUP)
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        if req.path.endswith("/members"):
            assert await req.json() == {"members": ["u"]}
            writes.append("add_members" if req.method == "POST" else "remove_members")
        elif req.path.endswith("/pin"):
            assert await req.json() == {"pinned": True}
            writes.append("pin")
        else:
            writes.append("rename")
        return web.json_response(
            dict(id="op", accountId="a", kind="group_mutation", state="queued"), status=202
        )

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    instance, ctx = plugin([robot(await serve(native), admin_token_file=str(token))])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    page = (await call("list"))[1]
    assert (await call("list", search="different", cursor=page["cursor"]))[0] == 400
    params = dict(scope=page["scope"], room=ROOM)
    params["revision"] = (await call("detail", **params))[1]["revision"]
    for uid in ("me", "owner"):
        assert (await call("remove", value=uid, **params))[0] in (400, 403)
    for action, value in [("name", "新群名"), ("pin", True), ("add", "u"), ("remove", "u")]:
        assert await call(action, value=value, **params) == (200, {"status": "accepted"})
    member_outcome = "partial"
    for _ in range(2):
        assert (await call("add", value="u", **params))[1]["status"] == "partial"
    account["ownUsername"] = "other"
    assert (await call("name", value="错误账号", **params))[0] == 409
    assert writes == ["rename", "pin", "add_members", "remove_members", "add_members"]


async def test_group_sync_status_dedup_failures_partial_and_abort(serve, monkeypatch):
    import asyncio

    from conftest import module
    from test_connection_recovery import MemoryKV

    GroupPanel = module("group_panel").GroupPanel

    kv = MemoryKV()
    account = dict(id="a", ownUsername="me", authenticated=True)
    refreshed = []
    mode = {"page2_status": 200, "switch_after": 0, "cancel_after": 0}
    panel_ref = {}
    items = {
        "ok@chatroom": dict(id="ok@chatroom", roomId="ok@chatroom", name="在线", isInGroup=True),
        "left@chatroom": dict(
            id="left@chatroom", roomId="left@chatroom", name="退群", isInGroup=True
        ),
        "del@chatroom": dict(id="del@chatroom", roomId="del@chatroom", name="删除", isInGroup=True),
        "unk@chatroom": dict(id="unk@chatroom", roomId="unk@chatroom", name="未知", isInGroup=True),
        "err403@chatroom": dict(
            id="err403@chatroom", roomId="err403@chatroom", name="无权限", isInGroup=True
        ),
        "err404@chatroom": dict(
            id="err404@chatroom", roomId="err404@chatroom", name="不存在", isInGroup=True
        ),
        "opfail@chatroom": dict(
            id="opfail@chatroom", roomId="opfail@chatroom", name="失败", isInGroup=True
        ),
        "already@chatroom": dict(
            id="already@chatroom", roomId="already@chatroom", name="已退", isInGroup=False
        ),
    }

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        if req.path.endswith("/a"):
            return web.json_response(account)
        if req.path.endswith("/groups"):
            cursor = req.query.get("cursor", "")
            if not cursor:
                page = [
                    items["ok@chatroom"],
                    items["ok@chatroom"],
                    items["left@chatroom"],
                    items["already@chatroom"],
                    items["del@chatroom"],
                ]
                return web.json_response(dict(items=page, nextCursor="p2"))
            if mode["page2_status"] != 200:
                return web.Response(status=mode["page2_status"])
            page = [
                items["ok@chatroom"],
                items["unk@chatroom"],
                items["err403@chatroom"],
                items["err404@chatroom"],
                items["opfail@chatroom"],
            ]
            return web.json_response(dict(items=page))
        if req.path.endswith("/refresh"):
            room_id = req.path.split("/")[-2]
            refreshed.append(room_id)
            if mode["switch_after"] and len(refreshed) == mode["switch_after"]:
                account["ownUsername"] = "switched"
            if mode["cancel_after"] and len(refreshed) == mode["cancel_after"]:
                await panel_ref["panel"].handle(
                    bot, {"bot_id": "native-1", "action": "cancel_sync"}
                )
            if room_id == "err403@chatroom":
                return web.Response(status=403)
            if room_id == "err404@chatroom":
                return web.Response(status=404)
            return web.json_response(
                dict(id=room_id, accountId="a", kind="metadata", state="queued"), status=202
            )
        if "/operations/" in req.path:
            op_id = req.path.rsplit("/", 1)[-1]
            state = "failed" if op_id == "opfail@chatroom" else "succeeded"
            return web.json_response(
                dict(id=op_id, accountId="a", kind="metadata", state=state)
            )
        room_id = req.path.rsplit("/", 1)[-1]
        if room_id == "left@chatroom" and "left@chatroom" in refreshed:
            return web.json_response(dict(items[room_id], isInGroup=False))
        if room_id == "del@chatroom":
            return web.json_response(dict(items[room_id], deleted=True))
        if room_id == "unk@chatroom":
            return web.json_response(dict(items[room_id], isInGroup=None))
        return web.json_response(items[room_id])

    bot = robot(await serve(native), id="native-1")
    panel = GroupPanel(kv)
    panel.sync_interval = 0
    panel_ref["panel"] = panel
    listing = await panel.handle(bot, {"bot_id": "native-1", "action": "list"})
    scope = listing["scope"]

    # Full deduplicated sync with mixed outcomes and failures.
    res = await panel.handle(bot, {"bot_id": "native-1", "action": "sync_status", "scope": scope})
    assert res == dict(
        ok=True,
        checked=7,
        joined=1,
        left=1,
        deleted=1,
        unknown=1,
        failed=3,
        partial=False,
    )
    assert refreshed.count("ok@chatroom") == 1
    assert "already@chatroom" not in refreshed

    # Mid-pagination failure returns partial=True with page-1 counts.
    refreshed.clear()
    mode["page2_status"] = 502
    partial_res = await panel.handle(
        bot, {"bot_id": "native-1", "action": "sync_status", "scope": scope}
    )
    assert partial_res["partial"] is True
    assert partial_res["checked"] == 3 and partial_res["joined"] == 1
    assert partial_res["left"] == 1 and partial_res["deleted"] == 1

    # cancel_sync stops submitting further requests and marks partial=True.
    refreshed.clear()
    mode["page2_status"] = 200
    mode["cancel_after"] = 1
    cancel_res = await panel.handle(
        bot, {"bot_id": "native-1", "action": "sync_status", "scope": scope}
    )
    assert cancel_res["partial"] is True and cancel_res["checked"] == 1
    assert len(refreshed) == 1

    # Single-group sync returns removal/outcome and preserves state on 404.
    refreshed.clear()
    single_left = await panel.handle(
        bot, {"bot_id": "native-1", "action": "sync", "scope": scope, "room": "left@chatroom"}
    )
    assert single_left == {"ok": True, "outcome": "left", "removed": True, "group": None}
    single_ok = await panel.handle(
        bot, {"bot_id": "native-1", "action": "sync", "scope": scope, "room": "ok@chatroom"}
    )
    assert single_ok["ok"] is True and single_ok["outcome"] == "joined"
    assert single_ok["removed"] is False and single_ok["group"]["room"] == "ok@chatroom"
    single_err = await panel.handle(
        bot, {"bot_id": "native-1", "action": "sync", "scope": scope, "room": "err404@chatroom"}
    )
    assert "reason" in single_err

    # Account change mid-sync stops subsequent refresh_group calls and raises 409.
    refreshed.clear()
    mode["cancel_after"] = 0
    mode["switch_after"] = 1
    raised = None
    try:
        await panel.handle(bot, {"bot_id": "native-1", "action": "sync_status", "scope": scope})
    except Exception as error:
        raised = error
    assert getattr(raised, "status", None) == 409
    assert len(refreshed) == 1
    await asyncio.sleep(0)


async def test_group_list_hydrates_missing_membership_from_detail(serve, monkeypatch):
    from conftest import module
    from test_connection_recovery import MemoryKV

    GroupPanel = module("group_panel").GroupPanel
    kv = MemoryKV()
    account = dict(id="a", ownUsername="me", authenticated=True)
    refreshed = []
    unk_joined = {"value": False}

    def list_row(room, title):
        return dict(
            id=room,
            roomId=room,
            displayName=title,
            ownerId="owner",
            announcement=None,
            isInGroup=None,
            administratorIds=None,
            name=None,
        )

    details = {
        "joined@chatroom": dict(
            id="joined@chatroom",
            roomId="joined@chatroom",
            name="开发群",
            displayName="开发群",
            ownerId="owner",
            administratorIds=["me"],
            isInGroup=True,
        ),
        "left@chatroom": dict(
            id="left@chatroom",
            roomId="left@chatroom",
            name="已退群",
            displayName="已退群",
            ownerId="owner",
            isInGroup=False,
        ),
        "del@chatroom": dict(
            id="del@chatroom",
            roomId="del@chatroom",
            name="已删群",
            displayName="已删群",
            ownerId="owner",
            deleted=True,
        ),
        "unk@chatroom": dict(
            id="unk@chatroom",
            roomId="unk@chatroom",
            name="未知群",
            displayName="未知群",
            ownerId="owner",
            isInGroup=None,
        ),
    }

    search_status = {"code": 200}
    split_empty_page = {"enabled": False}

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        if req.path.endswith("/a"):
            return web.json_response(account)
        if req.path.endswith("/groups"):
            if search_status["code"] != 200:
                return web.Response(status=search_status["code"])
            cursor = req.query.get("cursor", "")
            if split_empty_page["enabled"]:
                if not cursor:
                    return web.json_response(
                        dict(
                            items=[
                                list_row("left@chatroom", "已退群"),
                                list_row("del@chatroom", "已删群"),
                            ],
                            nextCursor="p2",
                        )
                    )
                return web.json_response(
                    dict(
                        items=[
                            list_row("joined@chatroom", "开发群(旧)"),
                            list_row("unk@chatroom", "未知群"),
                            list_row("err@chatroom", "读取失败群"),
                        ]
                    )
                )
            rows = [
                list_row("joined@chatroom", "开发群(旧)"),
                list_row("left@chatroom", "已退群"),
                list_row("del@chatroom", "已删群"),
                list_row("unk@chatroom", "未知群"),
                list_row("err@chatroom", "读取失败群"),
            ]
            return web.json_response(dict(items=rows))
        if req.path.endswith("/refresh"):
            room_id = req.path.split("/")[-2]
            refreshed.append(room_id)
            if room_id == "unk@chatroom":
                unk_joined["value"] = True
            if room_id == "err@chatroom":
                return web.Response(status=404)
            return web.json_response(
                dict(id=room_id, accountId="a", kind="metadata", state="queued"), status=202
            )
        if "/operations/" in req.path:
            op_id = req.path.rsplit("/", 1)[-1]
            return web.json_response(
                dict(id=op_id, accountId="a", kind="metadata", state="succeeded")
            )
        room_id = req.path.rsplit("/", 1)[-1]
        if room_id == "err@chatroom":
            return web.Response(status=404)
        item = dict(details[room_id])
        if room_id == "unk@chatroom" and unk_joined["value"]:
            item["isInGroup"] = True
        return web.json_response(item)

    bot = robot(await serve(native), id="native-1")
    panel = GroupPanel(kv)
    panel.sync_interval = 0

    # Empty filtered page still preserves signed nextCursor.
    split_empty_page["enabled"] = True
    empty_page = await panel.handle(bot, {"bot_id": "native-1", "action": "list"})
    assert empty_page["items"] == [] and empty_page["cursor"]
    assert empty_page["can_enumerate"] is True
    page2 = await panel.handle(
        bot, {"bot_id": "native-1", "action": "list", "cursor": empty_page["cursor"]}
    )
    assert [g["room"] for g in page2["items"]] == [
        "joined@chatroom",
        "unk@chatroom",
        "err@chatroom",
    ]
    assert page2["items"][0]["role"] == "管理员"
    assert page2["items"][0]["name"] == "开发群"
    assert page2["items"][0]["joined"] is True
    assert page2["items"][1]["joined"] is False
    assert page2["items"][2]["joined"] is False
    assert "category" not in page2["items"][0] and "hidden" not in page2["items"][0]

    # Removed hide/unhide/category parameters are rejected with 400.
    scope = empty_page["scope"]
    for bad in (
        {"bot_id": "native-1", "action": "hide", "scope": scope, "room": "joined@chatroom"},
        {"bot_id": "native-1", "action": "unhide", "scope": scope, "room": "joined@chatroom"},
        {"bot_id": "native-1", "action": "list", "category": "hidden"},
    ):
        raised = None
        try:
            await panel.handle(bot, bad)
        except Exception as error:
            raised = error
        assert getattr(raised, "status", None) == 400

    # sync_status hydrates before skipping left/deleted, refreshes joined/unk/err only.
    split_empty_page["enabled"] = False
    sync_res = await panel.handle(
        bot, {"bot_id": "native-1", "action": "sync_status", "scope": scope}
    )
    assert sync_res == dict(
        ok=True, checked=3, joined=2, left=0, deleted=0, unknown=0, failed=1, partial=False
    )
    assert "left@chatroom" not in refreshed
    assert "del@chatroom" not in refreshed

    after = await panel.handle(bot, {"bot_id": "native-1", "action": "list"})
    by_room = {g["room"]: g for g in after["items"]}
    assert by_room["joined@chatroom"]["joined"] is True
    assert by_room["unk@chatroom"]["joined"] is True
    assert by_room["err@chatroom"]["joined"] is False

    # Empty-keyword 400 sets can_enumerate=False.
    search_status["code"] = 400
    no_enum = await panel.handle(bot, {"bot_id": "native-1", "action": "list"})
    assert no_enum["can_enumerate"] is False and no_enum["items"] == []


async def test_group_permissions_and_pin_receipts(serve, tmp_path, monkeypatch):
    from test_connection_recovery import MemoryKV
    from test_native_client import member_lookup

    kv = MemoryKV()
    group = dict(GROUP, joinApproval=False)
    member = member_lookup("u")
    writes = []
    pin = dict(
        id=7,
        messageId="m",
        serverId="902",
        messageType=1,
        summary="通知",
        senderId="u",
        pinnedById="me",
    )
    pins = [pin]
    unavailable = False
    lose_role_receipt = False
    sync_ok = True
    syncs = []

    async def native(req):
        nonlocal unavailable
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server", version="4.16.0"))
        if req.path.endswith("/a"):
            return web.json_response(dict(id="a", ownUsername="me", authenticated=True))
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[group]))
        if req.path.endswith("/members/u"):
            return web.json_response(member)
        if req.path.endswith("/members"):
            return web.json_response(dict(items=[dict(id="u", username="u")]))
        if req.path.endswith("/refresh"):
            syncs.append(req.path)
            if not sync_ok:
                return web.Response(status=503)
            return web.json_response(
                dict(id="sync", accountId="a", kind="metadata", state="succeeded")
            )
        if req.method == "GET":
            if req.path.endswith("/pins"):
                if unavailable:
                    unavailable = False
                    return web.Response(status=503)
                return web.json_response(dict(items=pins))
            return web.json_response(group)
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        assert "Idempotency-Key" not in req.headers
        writes.append((req.method, req.path.split(ROOM)[1]))
        if req.path.endswith("/join-approval"):
            assert await req.json() == {"required": True}
            return web.Response(status=503)
        if req.path.endswith("/pins/8"):
            pins.pop()
            unavailable = True
            return web.Response(status=503)
        if req.path.endswith("/pins/7"):
            pins.pop()
            return web.Response(status=503)
        if lose_role_receipt:
            return web.Response(status=503)
        group["administratorIds"] = ["u"] if req.method == "PUT" else []
        return web.json_response(dict(administratorIds=group["administratorIds"]))

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    instance, ctx = plugin([robot(await serve(native), admin_token_file=str(token))])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    params = dict(scope=(await call("list"))[1]["scope"], room=ROOM)

    async def edit(action, value):
        data = (await call("detail", **params))[1]
        return await call(action, **params, revision=data["revision"], value=value)

    assert (await edit("promote", "u"))[0] == 403
    group.update(ownerId="me", administratorIds=[])
    member = member_lookup("u", "unconfirmed", id="u")
    assert (await edit("promote", "u"))[0] == 409
    member = member_lookup("u", member={"username": "other"})
    assert (await edit("promote", "u"))[0] == 409
    member = member_lookup("u", member={"username": "u", "id": "u"})
    assert (await edit("promote", "u"))[1]["status"] == "accepted"
    assert (await edit("demote", "u"))[1]["status"] == "accepted"
    for _ in range(2):
        assert (await edit("approval", True))[1]["status"] == "needs_review"
    lose_role_receipt = True
    assert (await edit("promote", "u"))[1]["status"] == "needs_review"
    detail = (await call("detail", **params))[1]
    assert detail["group"]["approvalPending"] and detail["group"]["administratorPending"]
    assert (await call("members", **params))[1]["items"][0]["pending"]
    assert syncs
    sync_ok = False
    group["joinApproval"] = True
    group["administratorIds"] = ["u"]
    detail = (await call("detail", **params))[1]
    assert detail["group"]["approvalPending"] and detail["group"]["administratorPending"]
    assert (await edit("demote", "u"))[1]["status"] == "needs_review"
    sync_ok = True
    group["administratorIds"] = None
    detail = (await call("detail", **params))[1]
    assert detail["verified"] and not detail["group"]["approvalPending"]
    assert detail["group"]["administratorPending"]
    group["administratorIds"] = ["u"]
    assert (await call("sync", **params))[1]["verified"]
    assert not (await call("members", **params))[1]["items"][0]["pending"]
    assert not (await call("detail", **params))[1]["group"]["administratorPending"]
    assert (await edit("approval", True))[1]["status"] == "accepted"
    selected = (await call("pins", **params))[1]["items"][0]
    assert selected["summary"] == "通知"
    assert (await edit("unpin", selected["selection"]))[1]["verified"] is True
    pins.append(dict(pin, id=8, serverId="903"))
    selected = (await call("pins", **params))[1]["items"][0]
    assert (await edit("unpin", selected["selection"]))[1]["status"] == "needs_review"
    assert (await call("pins", **params))[1]["verified"] is True
    assert all(v.get("status") != "needs_review" for v in kv.data.values() if isinstance(v, dict))
    assert writes == [
        ("PUT", "/administrators/u"),
        ("DELETE", "/administrators/u"),
        ("PUT", "/join-approval"),
        ("PUT", "/administrators/u"),
        ("DELETE", "/pins/7"),
        ("DELETE", "/pins/8"),
    ]
    assert "通知" not in str(kv.data)
