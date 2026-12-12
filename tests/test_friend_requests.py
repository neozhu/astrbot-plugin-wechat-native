import asyncio
import hashlib
import json
import time

import pytest
from aiohttp import web
from conftest import module
from test_adapter import message, native_event
from test_connection_alerts import AlertContext, chat_event
from test_connection_recovery import MemoryKV
from test_history_tools import tool_event


def contact_operation(action, **outcome):
    return {
        "id": "op-1",
        "accountId": "a",
        "kind": "contact_mutation",
        "state": "succeeded",
        "result": {"action": action, "remoteOutcome": "accepted", **outcome},
    }


async def test_search_and_send_checks_scope_and_recovers_lost_admission(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    posts = []

    async def native(req):
        assert req.path.startswith("/v1/accounts/a/")
        if req.path.endswith("/search/contacts"):
            assert req.headers["Authorization"] == "Bearer fake"
            assert await req.json() == {"query": "alice_wechat"}
            return web.json_response(
                {
                    "displayName": "Alice",
                    "contactId": None,
                    "recipientRef": "native-ref",
                    "expiresAt": int(time.time()) + 60,
                }
            )
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        if req.method == "POST":
            posts.append((req.headers["Idempotency-Key"], await req.json()))
            return web.json_response({}, status=503)
        assert req.path.endswith("/contact-mutations/by-idempotency-key")
        assert req.query["key"] == posts[0][0]
        return web.json_response(contact_operation("send_request"))

    try:
        url = await serve(native)
        adapter.client.api_url = adapter.admin_client.api_url = url + "/v1"
        assert not json.loads(await plugin.wechat_send_friend_request(event, "guessed"))["ok"]
        found = json.loads(await plugin.wechat_search_contact(event, "alice_wechat"))
        ref = found["recipientRef"]
        for _ in range(2):
            sent = json.loads(await plugin.wechat_send_friend_request(event, ref, "你好"))
            assert sent["ok"] and sent["operationId"] == "op-1"
        assert len(posts) == 1 and posts[0][0]
        assert posts[0][1] == {"recipientRef": ref, "message": "你好"}
    finally:
        await adapter.terminate()


def pending(request_id, **updates):
    return {
        "id": request_id,
        "direction": "incoming",
        "actionable": True,
        "isContact": False,
        "displayName": "Alice",
        "message": "你好",
        "updatedAt": 1760123123,
        "version": "new-version",
        **updates,
    }


async def test_contact_search_returns_labels_from_native(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    event.role = "admin"

    async def handler(req):
        assert req.path == "/v1/accounts/a/contacts"
        assert req.query["search"] == "zs"
        return web.json_response(
            {
                "items": [
                    {
                        "id": "wxid_alice",
                        "username": "wxid_alice",
                        "relation": "friend",
                        "displayName": "张三",
                        "labels": [{"id": 7, "name": "同事", "private": "ignored"}],
                    }
                ]
            }
        )

    try:
        adapter.client.api_url = (await serve(handler)) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_list_contacts(event, " zs "))
        assert output["items"] == [
            {
                "username": "wxid_alice",
                "relation": "friend",
                "displayName": "张三",
                "labels": [{"id": 7, "name": "同事"}],
            }
        ]
    finally:
        await adapter.terminate()


async def test_refresh_contact_labels_reads_native_operation_before_listing(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    event.role = "admin"
    calls = []

    async def handler(req):
        calls.append((req.method, req.path.rsplit("/", 1)[-1]))
        op = {"id": "label-refresh", "accountId": "a", "kind": "metadata"}
        if req.method == "POST":
            return web.json_response({**op, "state": "queued"}, status=202)
        if req.path.endswith("/label-refresh"):
            return web.json_response({**op, "state": "succeeded"})
        return web.json_response({"items": [{"id": 14, "name": "已同步"}]})

    try:
        adapter.client.api_url = (await serve(handler)) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_list_contact_labels(event, refresh=True))
        assert output["items"] == [{"id": 14, "name": "已同步"}]
        assert calls == [("POST", "refresh"), ("GET", "label-refresh"), ("GET", "contact-labels")]
    finally:
        await adapter.terminate()


async def test_contact_labels_set_inspected_version_and_recover_same_receipt(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    calls = []

    async def handler(req):
        calls.append(req.method)
        if req.method == "GET":
            assert req.path == "/v1/accounts/a/contacts/wxid_alice"
            return web.json_response(
                {"id": "wxid_alice", "username": "wxid_alice", "privacyVersion": "v-current"}
            )
        assert req.path.endswith("/contacts/wxid_alice")
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        assert req.headers["Idempotency-Key"].startswith("astrbot-action-")
        assert await req.json() == {"labelIds": [12, 7], "expectedVersion": "v-current"}
        return web.json_response(
            contact_operation("set_labels", peerId="wxid_alice", labelIds=[12, 7]),
            status=202,
        )

    try:
        url = (await serve(handler)) + "/v1"
        adapter.client.api_url = adapter.admin_client.api_url = url
        plugin = object.__new__(module("main").WeChatNativePlugin)
        assert not json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", [12]))[
            "ok"
        ]
        assert not calls
        event.role = "admin"
        wecom = json.loads(await plugin.wechat_set_contact_labels(event, "person@openim", [12]))
        assert wecom["status"] == "not_available"
        assert "企微联系人不支持普通微信标签" in wecom["message"]
        assert not calls
        for _ in range(2):
            output = json.loads(
                await plugin.wechat_set_contact_labels(event, "wxid_alice", [12, 7])
            )
            assert output["status"] == "success"
        assert calls == ["GET", "PATCH"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "native_version,use_key", [((4, 1, 0), True), ((4, 2, 0), False), (None, True)]
)
async def test_setting_contact_labels_polls_the_native_operation(
    serve, tmp_path, native_version, use_key
):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = native_version
    adapter.client.poll_interval = 0
    event.role = "admin"
    calls = []

    async def handler(req):
        calls.append((req.method, req.path))
        if req.path == "/v1/accounts/a/operations/op-1":
            assert req.headers["Authorization"] == "Bearer synthetic-admin"
            return web.json_response(
                contact_operation("set_labels", peerId="wxid_alice", labelIds=[7, 12])
            )
        assert req.path == "/v1/accounts/a/contacts/wxid_alice"
        if req.method == "GET":
            assert req.headers["Authorization"] == "Bearer fake"
            return web.json_response(
                {"id": "wxid_alice", "username": "wxid_alice", "privacyVersion": "v-current"}
            )
        assert req.method == "PATCH"
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        assert ("Idempotency-Key" in req.headers) is use_key
        assert await req.json() == {"labelIds": [12, 7], "expectedVersion": "v-current"}
        admission = contact_operation("set_labels")
        admission["state"] = "queued"
        return web.json_response(admission, status=202)

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", [12, 7]))
        assert output["status"] == "success"
        assert output["operationId"] == "op-1"
        assert "待微信同步" in output["message"]
        replay = json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", [7, 12]))
        assert replay["operationId"] == "op-1" and replay["replayed"]
        assert [method for method, _ in calls] == ["GET", "PATCH", "GET"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "requested,readback,confirmed",
    [
        ([12, 7], {"labels": [{"id": 7}, {"id": 12}]}, True),
        ([12, 7], {"labels": [{"id": 7}]}, False),
        ([], {"labels": []}, True),
        ([], {}, False),
        ([], {"labels": [{"id": False}]}, False),
        ([], {"accountId": "other", "labels": []}, False),
    ],
)
async def test_lost_keyless_label_receipt_uses_only_valid_contact_state(
    serve, tmp_path, requested, readback, confirmed
):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 2, 0)
    event.role = "admin"
    calls = []

    async def handler(req):
        assert req.path == "/v1/accounts/a/contacts/wxid_alice"
        calls.append(req.method)
        if req.method == "PATCH":
            assert "Idempotency-Key" not in req.headers
            assert (await req.json())["labelIds"] == requested
            return web.json_response({}, status=503)
        assert req.headers["Authorization"] == "Bearer fake"
        contact = {"id": "wxid_alice", "username": "wxid_alice"}
        if calls == ["GET"]:
            contact["privacyVersion"] = "inspected"
        else:
            contact.update(readback)
        return web.json_response(contact)

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", requested))
        assert "operationId" not in output
        assert output["status"] == ("success" if confirmed else "needs_review")
        assert output["message"] == (
            "当前联系人标签已符合请求。" if confirmed else "设置结果尚未确认。"
        )
        assert calls == ["GET", "PATCH", "GET"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("operation_retained", [True, False])
async def test_upgraded_label_intent_checks_its_original_key_before_delayed_readback(
    serve, tmp_path, operation_retained
):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 2, 0)
    event.role = "admin"
    username, labels, key = "wxid_alice", [12, 7], "original-astrbot-key"
    target = hashlib.sha256(json.dumps([username]).encode()).hexdigest()
    legacy_data = {"username": username, "label_ids": labels}
    old_digest = hashlib.sha256(json.dumps(legacy_data).encode()).hexdigest()
    adapter.state.claim_action(
        "a", "peer", "m1", "set_labels", key, old_digest, target, None, "bot", time.time()
    )
    calls = []

    async def handler(req):
        assert req.method == "GET"
        calls.append(req.path)
        if req.path == "/v1/accounts/a/contact-mutations/by-idempotency-key":
            assert req.query["key"] == key
            if operation_retained:
                return web.json_response(
                    contact_operation("set_labels", peerId=username, labelIds=labels)
                )
            return web.json_response({"error": {"code": "not_found"}}, status=404)
        assert req.path == "/v1/accounts/a/contacts/wxid_alice"
        assert req.headers["Authorization"] == "Bearer fake"
        return web.json_response(
            {"id": username, "username": username, "labels": [{"id": 7}, {"id": 12}]}
        )

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(handler) + "/v1"
        await adapter.actions.recover()
        await adapter.actions.recover()
        assert len(calls) == 1
        plugin = object.__new__(module("main").WeChatNativePlugin)
        if not operation_retained:
            wrong_order = json.loads(
                await plugin.wechat_set_contact_labels(event, username, [7, 12])
            )
            assert wrong_order["status"] == "needs_review"
            assert len(calls) == 1
        output = json.loads(await plugin.wechat_set_contact_labels(event, username, labels))
        assert output["status"] == "success"
        if operation_retained:
            assert output["operationId"] == "op-1"
            assert len(calls) == 1
        else:
            assert output["message"] == "当前联系人标签已符合请求。"
            assert len(calls) == 2
    finally:
        await adapter.terminate()


async def test_v41_label_admission_loss_recovers_by_the_submitted_key(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 1, 0)
    event.role = "admin"
    submitted = []

    async def handler(req):
        if req.path == "/v1/accounts/a/contact-mutations/by-idempotency-key":
            assert req.method == "GET" and req.query["key"] == submitted[0]
            return web.json_response(
                contact_operation("set_labels", peerId="wxid_alice", labelIds=[7])
            )
        assert req.path == "/v1/accounts/a/contacts/wxid_alice"
        if req.method == "PATCH":
            submitted.append(req.headers["Idempotency-Key"])
            return web.json_response({}, status=503)
        return web.json_response(
            {"id": "wxid_alice", "username": "wxid_alice", "privacyVersion": "initial"}
        )

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", [7]))
        assert output["status"] == "success" and output["operationId"] == "op-1"
        assert len(submitted) == 1
    finally:
        await adapter.terminate()


async def test_keyless_label_intent_restarts_without_listing_contacts(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, msg = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 2, 0)
    event.role = "admin"
    calls = []
    labels = []

    async def handler(req):
        if req.path == "/v1/accounts/a/messages/m2":
            return web.json_response(msg)
        if req.method == "GET" and req.path == "/v1/accounts/a/contacts/user":
            return web.json_response({"id": "user", "username": "user"})
        calls.append((req.method, req.path))
        assert req.path == "/v1/accounts/a/contacts/wxid_alice"
        if req.method == "PATCH":
            assert "Idempotency-Key" not in req.headers
            return web.json_response({}, status=503)
        return web.json_response(
            {
                "id": "wxid_alice",
                "username": "wxid_alice",
                "privacyVersion": "version",
                "labels": labels,
            }
        )

    try:
        url = await serve(handler) + "/v1"
        adapter.client.api_url = adapter.admin_client.api_url = url
        plugin = object.__new__(module("main").WeChatNativePlugin)
        output = json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", [12, 7]))
        assert output["status"] == "needs_review"
        cfg = dict(adapter.config)
        await adapter.terminate()
        adapter = module("adapter").WeChatNativeAdapter(
            cfg, {}, asyncio.Queue(), state_dir=tmp_path
        )
        adapter.bot_self_id = "bot"
        adapter.client.api_url = adapter.admin_client.api_url = url
        await adapter.client.open()
        # Recovery uses the submission mode persisted with the action intent.
        await adapter.actions.recover()
        assert [method for method, _ in calls] == ["GET", "PATCH", "GET"]
        labels.extend([{"id": 7}, {"id": 12}])
        msg.update(id="m2", serverId="901")
        await adapter.process_native_event(native_event(msg, "2"))
        event = adapter._events["m2"]
        event.role = "admin"
        output = json.loads(await plugin.wechat_set_contact_labels(event, "wxid_alice", [7, 12]))
        assert output["message"] == "当前联系人标签已符合请求。"
        assert "operationId" not in output
        assert [method for method, _ in calls] == ["GET", "PATCH", "GET", "GET"]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("native_state", [None, "running", "needs_review"])
async def test_label_retry_requires_a_new_trigger_and_the_same_set(serve, tmp_path, native_state):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, msg = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 2, 0)
    adapter.client.poll_interval = 0
    event.role = "admin"
    posts = []
    contact_version = "initial"

    async def handler(req):
        if req.path.startswith("/v1/accounts/a/messages/"):
            return web.json_response(msg)
        if req.method == "GET" and req.path == "/v1/accounts/a/contacts/user":
            return web.json_response({"id": "user", "username": "user", "displayName": "User"})
        if req.path == "/v1/accounts/a/operations/op-1":
            operation = contact_operation("set_labels")
            operation["state"] = native_state
            return web.json_response(operation)
        assert req.path == "/v1/accounts/a/contacts/wxid_alice"
        if req.method == "GET":
            return web.json_response(
                {
                    "id": "wxid_alice",
                    "username": "wxid_alice",
                    "privacyVersion": contact_version,
                    "labels": [],
                }
            )
        assert req.method == "PATCH" and "Idempotency-Key" not in req.headers
        posts.append(await req.json())
        if len(posts) == 1:
            if native_state is None:
                return web.json_response({}, status=503)
            operation = contact_operation("set_labels")
            operation["state"] = "queued"
            return web.json_response(operation, status=202)
        return web.json_response(
            {
                **contact_operation("set_labels", peerId="wxid_alice", labelIds=[7, 12]),
                "id": "op-retry",
            },
            status=202,
        )

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(handler) + "/v1"
        plugin = object.__new__(module("main").WeChatNativePlugin)

        async def submit(current, labels, retry=False):
            return json.loads(
                await plugin.wechat_set_contact_labels(
                    current, "wxid_alice", labels, retry_unconfirmed=retry
                )
            )

        async def next_event(cursor):
            msg.update(id=f"m{cursor}", serverId=str(900 + cursor))
            await adapter.process_native_event(native_event(msg, str(cursor)))
            incoming = adapter._events[msg["id"]]
            incoming.role = "admin"
            return incoming

        initial_status = "pending" if native_state == "running" else "needs_review"
        assert (await submit(event, [12, 7]))["status"] == initial_status
        assert (await submit(event, [7, 12], retry=True))["status"] == initial_status
        assert (await submit(await next_event(2), [12], retry=True))["status"] == initial_status
        assert (await submit(await next_event(3), [7, 12]))["status"] == initial_status
        assert posts == [{"labelIds": [12, 7], "expectedVersion": "initial"}]
        contact_version = "refreshed"
        retry_event = await next_event(4)
        retried = await submit(retry_event, [7, 12], retry=True)
        if native_state == "running":
            assert retried["status"] == "pending" and len(posts) == 1
        else:
            assert retried["status"] == "success" and retried["operationId"] == "op-retry"
            assert posts[1:] == [{"labelIds": [7, 12], "expectedVersion": "refreshed"}]
            assert (await submit(retry_event, [7, 12], retry=True))["replayed"]
            assert len(posts) == 2
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "verb,method,path,name,label_id,receipt",
    [
        (
            "create",
            "POST",
            "/contact-labels",
            "朋友",
            -1,
            {"label": {"id": 7, "name": "朋友"}, "reused": True, "remoteOutcome": "not_applicable"},
        ),
        (
            "rename",
            "PATCH",
            "/contact-labels/7",
            "朋友",
            7,
            {"label": {"id": 7, "name": "朋友"}, "remoteOutcome": "not_applicable"},
        ),
        ("delete", "DELETE", "/contact-labels/7", "", 7, {"labelId": 7}),
    ],
)
async def test_contact_label_catalog_edits_use_admin_and_safe_receipts(
    serve, tmp_path, verb, method, path, name, label_id, receipt
):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    event.role = "admin"
    calls = []

    async def handler(req):
        calls.append(req.method)
        if req.method == "GET":
            assert req.path.endswith("/contact-labels")
            assert req.headers["Authorization"] != "Bearer synthetic-admin"
            return web.json_response(
                {
                    "items": [{"id": 7, "name": "旧标签", "internal": "hidden"}],
                    "refreshPending": True,
                }
            )
        assert req.method == method and req.path == "/v1/accounts/a" + path
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        assert "Idempotency-Key" not in req.headers
        if name:
            assert await req.json() == {"name": name}
        return web.json_response(contact_operation(f"{verb}_label", **receipt), status=202)

    try:
        url = (await serve(handler)) + "/v1"
        adapter.client.api_url = adapter.admin_client.api_url = url
        plugin = object.__new__(module("main").WeChatNativePlugin)
        listing = json.loads(await plugin.wechat_list_contact_labels(event))
        assert listing["items"] == [{"id": 7, "name": "旧标签"}]
        assert listing["refreshPending"] is True
        output = json.loads(await plugin.wechat_manage_contact_label(event, verb, name, label_id))
        assert output["status"] == "success"
        if name:
            assert output["items"] == [{"id": 7, "name": name}]
        assert (
            json.loads(await plugin.wechat_manage_contact_label(event, verb, name, label_id))[
                "status"
            ]
            == "success"
        )
        assert calls == ["GET", method]
    finally:
        await adapter.terminate()


async def test_list_contacts_checks_friendship_from_saved_relationship(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    queries = []

    async def native(req):
        assert req.method == "GET" and req.path == "/v1/accounts/a/contacts"
        assert req.headers["Authorization"] == "Bearer fake"
        queries.append(dict(req.query))
        assert req.query["search"] == "alice_wechat"
        friend = req.query["relation"] == "friend"
        item = {
            "id": "wxid_alice",
            "username": "wxid_alice",
            "alias": "alice_wechat",
            "displayName": "Alice",
            "relation": "friend" if friend else "unknown",
        }
        after = req.query.get("cursor")
        return web.json_response(
            {
                "items": [item] if after or not friend else [{"id": "gone", "deleted": True}],
                "nextCursor": "next" if friend and not after else None,
                "coverage": {"partial": not friend},
            }
        )

    try:
        adapter.client.api_url = await serve(native) + "/v1"
        rejected = json.loads(await plugin.wechat_list_contacts(event))
        assert rejected["status"] == "permission_denied" and not queries
        event.role = "admin"
        first = json.loads(await plugin.wechat_list_contacts(event, "alice_wechat"))
        assert first["items"] == [] and first["nextCursor"] == "next"
        second = json.loads(
            await plugin.wechat_list_contacts(event, "alice_wechat", cursor=first["nextCursor"])
        )
        assert queries[-1]["cursor"] == "next"
        assert second["items"] == [
            {
                "username": "wxid_alice",
                "alias": "alice_wechat",
                "displayName": "Alice",
                "relation": "friend",
            }
        ]
        all_contacts = json.loads(await plugin.wechat_list_contacts(event, "alice_wechat", "all"))
        assert all_contacts["items"][0]["relation"] == "unknown"
        assert all_contacts["partial"] is True
    finally:
        await adapter.terminate()


async def test_list_followup_page_and_accept_current_version(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    pages, posts = [], []
    version = "new-version"
    confirmed = False

    async def native(req):
        if req.method == "POST":
            assert req.headers["Authorization"] == "Bearer synthetic-admin"
            assert req.path.endswith("/contact-requests/fr_target/accept")
            posts.append((req.headers["Idempotency-Key"], (await req.json())["expectedVersion"]))
            if version == "new-version":
                return web.json_response({"error": {"code": "stale_contact_request"}}, status=409)
            return web.json_response(
                contact_operation("accept_request", requestId="fr_target"), status=202
            )
        if req.path.endswith("/operations/op-1"):
            return web.json_response(contact_operation("accept_request", requestId="fr_target"))
        assert req.headers["Authorization"] == "Bearer fake"
        if req.path.endswith("/contact-requests"):
            assert req.query["actionable"] == "true" and req.query["direction"] == "incoming"
            assert req.query["search"] == "Alice"
            pages.append(req.query.get("cursor"))
            return web.json_response(
                {"items": [pending("fr_target", version="old")], "nextCursor": None}
                if pages[-1]
                else {"items": [pending("fr_other", displayName="Bob")], "nextCursor": "page-2"}
            )
        return web.json_response(pending("fr_target", version=version, isContact=confirmed))

    try:
        url = await serve(native)
        adapter.client.api_url = adapter.admin_client.api_url = url + "/v1"
        listing = json.loads(await plugin.wechat_list_friend_requests(event, "Alice"))
        assert pages == [None, "page-2"]
        assert listing["items"] == [
            {
                "requestId": "fr_target",
                "displayName": "Alice",
                "message": "你好",
                "updatedAt": 1760123123,
            }
        ]
        stale = json.loads(await plugin.wechat_accept_friend_request(event, "fr_target"))
        assert stale["reason"] == "stale_contact_request"
        version = "next-version"
        accepted = json.loads(await plugin.wechat_accept_friend_request(event, "fr_target"))
        assert accepted["ok"] and "已提交" in accepted["message"]
        confirmed = True
        accepted = json.loads(await plugin.wechat_accept_friend_request(event, "fr_target"))
        assert accepted["message"] == "已成功添加好友。"
        assert [v for _, v in posts] == ["new-version", "next-version"]
        assert len({key for key, _ in posts}) == 2
    finally:
        await adapter.terminate()


async def subscription_setup(serve, tmp_path, monkeypatch):
    calls = []

    async def native(req):
        calls.append(req.path)
        if req.path == "/v1/accounts/a":
            return web.json_response({"id": "a", "authenticated": True, "connection": "online"})
        if req.path == "/v1/status":
            return web.json_response({"serverId": "server-a"})
        if req.path.endswith("/contact-requests"):
            return web.json_response(
                {"items": [pending("fr_baseline")], "asOfEventCursor": "4", "nextCursor": None}
            )
        if "/contact-requests/" in req.path:
            return web.json_response(pending(req.path.rsplit("/", 1)[1]))
        return web.json_response({"error": {"code": "event_cursor_expired"}}, status=410)

    sdk_context, kv = AlertContext(), MemoryKV()
    url = await serve(native)
    sdk_context.robots[0].update(server_url=url, enable_friend_requests=True)

    async def start():
        adapter = module("adapter").WeChatNativeAdapter(
            sdk_context.robots[0], {}, asyncio.Queue(), state_dir=tmp_path
        )
        await adapter.client.open()
        return adapter

    platform = sdk_context.get_platform_inst
    adapter = await start()
    monkeypatch.setattr(
        sdk_context,
        "get_platform_inst",
        lambda bot_id: adapter if bot_id == "native-1" else platform(bot_id),
    )
    plugin = object.__new__(module("main").WeChatNativePlugin)
    plugin.alert_bindings = module("alert_binding").AlertBindingService(sdk_context, kv)
    from astrbot.core.star.star import star_map

    monkeypatch.setattr(star_map[type(plugin).__module__], "star_cls", plugin)
    return adapter, plugin, sdk_context, kv, calls, start


def updated(cursor, request_id="fr_new", **source):
    return {
        "cursor": str(cursor),
        "kind": "friend_request.updated",
        "data": {"requestId": request_id, **(source or {"source": "remote_sync"})},
    }


async def reply(command, event, *args):
    responses = [response async for response in command(event, *args)]
    assert event.is_stopped()
    return responses[0].get_plain_text()


async def test_friend_events_use_existing_dispatcher_and_skip_local_baseline_and_duplicates(
    serve, tmp_path, monkeypatch
):
    adapter, plugin, sdk_context, _, calls, _ = await subscription_setup(
        serve, tmp_path, monkeypatch
    )
    try:
        assert "已订阅" in await reply(plugin.friend_subscribe, chat_event())
        assert adapter.state.cursor == "0"
        await adapter.process_native_event(updated(3, "fr_replayed"))
        await adapter.process_native_event(updated(5, "fr_baseline"))
        await adapter.process_native_event(updated(6, "fr_local", action="send_request"))
        await adapter.process_native_event(updated(7))
        await adapter.process_native_event(updated(8))
        assert [path.rsplit("/", 1)[-1] for path in calls] == ["contact-requests", "fr_new"]
        assert len(sdk_context.sent) == 1 and "Alice" in sdk_context.sent[0][1]
        assert adapter.state.cursor == "8"
        with pytest.raises(module("native_client").NativeAPIError, match="event_cursor_expired"):
            await adapter.run()
        assert calls.count("/v1/accounts/a/events/stream") == 1
        assert "游标已过期" in sdk_context.sent[-1][1]
        assert adapter.state.cursor == "8"
    finally:
        await adapter.terminate()


async def test_friend_commands_require_admin_private_and_keep_connection_binding(
    serve, tmp_path, monkeypatch
):
    adapter, plugin, _, kv, calls, _ = await subscription_setup(serve, tmp_path, monkeypatch)
    try:
        for command in (plugin.friend_status, plugin.friend_subscribe, plugin.friend_unsubscribe):
            assert "管理员私聊" in await reply(command, chat_event(admin=False))
            assert "管理员私聊" in await reply(command, chat_event(private=False))
        assert not calls
        assert "已绑定" in await reply(plugin.bind_alert, chat_event())
        assert "已订阅" in await reply(plugin.friend_subscribe, chat_event(), "native-1")
        assert "telegram" in await reply(plugin.friend_status, chat_event())
        assert "已取消订阅" in await reply(plugin.friend_unsubscribe, chat_event())
        assert "未订阅" in await reply(plugin.friend_status, chat_event())
        assert set(kv.data) == {"connection_alert_binding:native-1"}
    finally:
        await adapter.terminate()


async def test_friend_binding_and_failed_attempt_survive_restart(serve, tmp_path, monkeypatch):
    adapter, plugin, sdk_context, kv, _, start = await subscription_setup(
        serve, tmp_path, monkeypatch
    )
    try:
        assert "已订阅" in await reply(plugin.friend_subscribe, chat_event())
        sdk_context.send_result = False
        await adapter.process_native_event(updated(5))
        assert len(sdk_context.sent) == 1
    finally:
        await adapter.terminate()
    adapter = await start()
    try:
        plugin.alert_bindings = module("alert_binding").AlertBindingService(sdk_context, kv)
        sdk_context.send_result = True
        await adapter.process_native_event(updated(6))
        await adapter.process_native_event(updated(7, "fr_another"))
        assert len(sdk_context.sent) == 2
        assert adapter.state.cursor == "7"
    finally:
        await adapter.terminate()


async def test_friend_tool_filter_changes_only_the_current_provider_request(serve, tmp_path):
    from astrbot.api.provider import ProviderRequest
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.provider.register import llm_tools

    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    group_adapter, group_event, _ = await tool_event(
        serve,
        tmp_path,
        enable_friend_requests=True,
        group_reply_mode="all",
        msg=message(threadId="room@chatroom"),
    )
    group_event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    tools = ToolSet(list(llm_tools.func_list))
    names = set(tools.names())
    friend_names = module("friend_requests").FRIEND_TOOLS
    try:
        for source in (event, group_event, chat_event()):
            req = ProviderRequest(func_tool=tools)
            await plugin.scope_friend_tools(source, req)
            assert set(req.func_tool.names()) == names - friend_names
            assert set(tools.names()) == names
            assert not json.loads(await plugin.wechat_list_friend_requests(source))["ok"]
        event.role = "admin"
        req = ProviderRequest(func_tool=tools)
        await plugin.scope_friend_tools(event, req)
        assert req.func_tool is tools and friend_names <= names
        output = json.loads(await plugin.wechat_send_friend_request(event, "ref"))
        assert output["status"] == "configuration_error"
    finally:
        await group_adapter.terminate()
        await adapter.terminate()


async def test_plugin_lifecycle_preserves_astrbot_log_filters():
    from astrbot.api import logger
    from test_connection_view import plugin

    instance, _ = plugin([])
    filters = tuple(logger.filters)
    try:
        await instance.initialize()
        assert tuple(logger.filters) == filters
    finally:
        await instance.terminate()
    assert tuple(logger.filters) == filters


async def test_wecom_group_search_keeps_native_reference_out_of_tools(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        enable_friend_requests=True,
        admin_token_file=str(token),
        allowed_groups=["known@chatroom"],
    )
    adapter.client.native_version = (4, 2, 0)
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    group_id, peer_id = "known@chatroom", "corp@openim"
    posts, lookups = [], []

    async def native(req):
        path = req.path.removeprefix("/v1/accounts/a")
        lookups.append(path)
        if path == f"/groups/{group_id}":
            return web.json_response({"id": group_id, "roomId": group_id, "isInGroup": True})
        if path == f"/groups/{group_id}/members/{peer_id}":
            return web.json_response(
                {
                    "groupId": group_id,
                    "username": peer_id,
                    "state": "present",
                    "member": {"id": peer_id, "username": peer_id},
                }
            )
        if path == "/search/contacts":
            assert req.headers["Authorization"] == "Bearer fake"
            assert await req.json() == {"query": peer_id, "groupId": group_id}
            return web.json_response(
                {
                    "source": "wecom",
                    "displayName": "公司联系人",
                    "contactId": None,
                    "recipientRef": "native-secret",
                    "expiresAt": int(time.time()) + 60,
                }
            )
        assert path == "/contact-requests" and req.method == "POST"
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        posts.append((req.headers["Idempotency-Key"], await req.json()))
        return web.json_response(
            contact_operation(
                "send_request",
                peerId=peer_id,
                wecomOutcome="request_sent",
                profileProjection="complete",
            )
        )

    try:
        url = (await serve(native)) + "/v1"
        adapter.client.api_url = adapter.admin_client.api_url = url
        denied = await plugin.wechat_search_contact(event, peer_id, "foreign@chatroom")
        assert json.loads(denied)["status"] == "permission_denied" and not lookups
        found = await plugin.wechat_search_contact(event, peer_id, group_id)
        assert "native-secret" not in found
        handle = json.loads(found)["recipientRef"]
        denied = await plugin.wechat_send_friend_request(event, "native-secret")
        assert json.loads(denied)["reason"] == "stale_recipient_reference" and not posts
        output = json.loads(await plugin.wechat_send_friend_request(event, handle, "你好"))
        assert output["wecomOutcome"] == "request_sent"
        assert posts == [(posts[0][0], {"recipientRef": "native-secret", "message": "你好"})]
    finally:
        await adapter.terminate()


async def test_contact_details_returns_exact_contact_and_requested_public_profile(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    peer = "corp@openim"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    calls = []

    async def native(req):
        calls.append(req.path)
        assert req.path == f"/v1/accounts/a/contacts/{peer}"
        assert req.headers["Authorization"] == "Bearer fake"
        return web.json_response(
            {
                "id": peer,
                "username": peer,
                "displayName": "张三",
                "remark": "同事",
                "relation": "unknown",
                "labels": [{"id": 7, "name": "客户"}],
                "region": {"country": "CN", "city": "深圳"},
                "gender": "female",
                "signature": "公开签名",
                "source": {"code": 17, "kind": "contact_card"},
                "addedAt": "2026-10-10T01:02:03Z",
                "privacyVersion": "secret-version",
                "classification": {
                    "category": "openim",
                    "openIm": {
                        "customInfo": [
                            {
                                "title": "公司",
                                "text": "示例公司",
                                "imageUrls": ["https://private.invalid/a"],
                            },
                            {"title": "职位", "text": "工程师", "action": {"tel": "1234567890"}},
                            {"title": "电话", "text": "1234567890"},
                            {"title": "部门", "text": "https://private.invalid/b"},
                        ]
                    },
                },
            }
        )

    try:
        adapter.client.api_url = (await serve(native)) + "/v1"
        denied = await plugin.wechat_get_contact_details(event, peer)
        assert json.loads(denied)["status"] == "permission_denied" and not calls
        event.role = "admin"
        nickname = await plugin.wechat_get_contact_details(event, "张三")
        assert json.loads(nickname)["status"] == "invalid_request" and not calls
        default = json.loads(await plugin.wechat_get_contact_details(event, peer))
        assert default["contact"] == {
            "username": peer,
            "displayName": "张三",
            "remark": "同事",
            "relation": "unknown",
            "labels": [{"id": 7, "name": "客户"}],
        }
        assert "尚无法确认" in default["message"]
        output = await plugin.wechat_get_contact_details(event, peer, include_profile=True)
        assert all(
            secret not in output for secret in ("secret-version", "1234567890", "private.invalid")
        )
        profile = json.loads(output)["contact"]["profile"]
        assert profile["source"] == "通过名片添加" and profile["gender"] == "female"
        assert profile["region"] == {"country": "CN", "city": "深圳"}
        assert profile["addedAt"] == "2026-10-10T01:02:03Z"
        assert profile["wecom"] == [
            {"title": "公司", "text": "示例公司"},
            {"title": "职位", "text": "工程师"},
        ]
    finally:
        await adapter.terminate()


async def test_contact_details_rechecks_pending_refresh_and_reads_same_target(serve, tmp_path):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    adapter.client.poll_interval = 0
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    calls = []
    peer, done = "wxid_person", False
    contact = {"id": peer, "username": peer, "relation": "friend"}
    op = {"id": "refresh-op", "accountId": "a", "kind": "metadata", "state": "running"}

    async def native(req):
        calls.append((req.method, req.path))
        assert req.headers["Authorization"] == "Bearer fake"
        if req.method == "POST":
            assert req.path == f"/v1/accounts/a/contacts/{peer}/refresh"
            return web.json_response(op, status=202)
        if req.path == "/v1/accounts/a/operations/refresh-op":
            return web.json_response(
                op
                | {
                    "state": "succeeded",
                    "result": {
                        "coverage": "known_identity",
                        "profileProjection": "complete",
                        "recordCount": 1,
                        "failedItems": 0,
                    },
                }
                if done
                else op
            )
        assert req.path == f"/v1/accounts/a/contacts/{peer}"
        return web.json_response(contact | {"remark": "新备注" if done else "旧备注"})

    try:
        adapter.client.api_url = (await serve(native)) + "/v1"
        first = json.loads(await plugin.wechat_get_contact_details(event, peer, refresh=True))
        assert first["status"] == "pending" and first["operationId"] == "refresh-op"
        assert first["contact"]["remark"] == "旧备注" and first["savedProfile"] is True
        done = True
        again = json.loads(await plugin.wechat_get_contact_details(event, peer, refresh=True))
        assert again["status"] == "success" and again["operationId"] == "refresh-op"
        assert again["contact"]["remark"] == "新备注" and again["savedProfile"] is False
        assert [path for method, path in calls if method == "POST"] == [
            f"/v1/accounts/a/contacts/{peer}/refresh"
        ]
        assert calls[-2:] == [
            ("GET", "/v1/accounts/a/operations/refresh-op"),
            ("GET", f"/v1/accounts/a/contacts/{peer}"),
        ]
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("code", ["wecom_context_required", "wecom_contact_required"])
async def test_wecom_search_reports_the_native_reason_for_missing_context(serve, tmp_path, code):
    adapter, event, _ = await tool_event(serve, tmp_path, enable_friend_requests=True)
    adapter.client.native_version = (4, 2, 0)
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)

    async def native(req):
        assert await req.json() == {"query": "corp@openim"}
        return web.json_response({"error": {"code": code, "message": "private"}}, status=400)

    try:
        adapter.client.api_url = (await serve(native)) + "/v1"
        output = await plugin.wechat_search_contact(event, "corp@openim")
        assert json.loads(output)["reason"] == code and "private" not in output
    finally:
        await adapter.terminate()


async def test_wecom_search_handle_is_bound_to_admin_and_expires(serve, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_adapter import native_event

    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    adapter.client.native_version = (4, 2, 0)
    event.role = "admin"
    plugin = object.__new__(module("main").WeChatNativePlugin)
    second = message(id="m2", serverId="902", threadId="second", senderId="second")
    now = 1760123123
    monkeypatch.setattr(module("friend_requests"), "time", SimpleNamespace(time=lambda: now))
    calls = []

    async def native(req):
        calls.append(req.path)
        if req.path.endswith("/messages/m2"):
            return web.json_response(second)
        if req.method == "GET" and req.path.endswith("/contacts/second"):
            return web.json_response({"id": "second", "username": "second"})
        assert req.path.endswith("/search/contacts")
        return web.json_response(
            {
                "source": "wecom",
                "displayName": "公司联系人",
                "contactId": None,
                "recipientRef": "native-secret",
                "expiresAt": now + 60,
            }
        )

    try:
        adapter.client.api_url = adapter.admin_client.api_url = (await serve(native)) + "/v1"
        found = json.loads(await plugin.wechat_search_contact(event, "corp@openim"))
        await adapter.process_native_event(native_event(second, "2"))
        other = adapter._event_queue.get_nowait()
        other.role = "admin"
        handle = found["recipientRef"]
        output = json.loads(await plugin.wechat_send_friend_request(other, handle))
        assert output["reason"] == "stale_recipient_reference"
        now += 60
        output = json.loads(await plugin.wechat_send_friend_request(event, handle))
        assert output["reason"] == "stale_recipient_reference"
        assert calls == [
            "/v1/accounts/a/search/contacts",
            "/v1/accounts/a/messages/m2",
            "/v1/accounts/a/contacts/second",
        ]
    finally:
        await adapter.terminate()


async def test_wecom_acceptance_recovers_by_original_key_and_waits_for_sync(serve, tmp_path):
    token = tmp_path / "admin-token"
    token.write_text("synthetic-admin")
    adapter, event, _ = await tool_event(
        serve, tmp_path, enable_friend_requests=True, admin_token_file=str(token)
    )
    event.role = "admin"
    adapter.client.native_version = (4, 2, 0)
    plugin = object.__new__(module("main").WeChatNativePlugin)
    posts, synced = [], False
    request_id, peer = "fr_corp", "corp@openim"

    async def native(req):
        path = req.path.removeprefix("/v1/accounts/a")
        if path == f"/contact-requests/{request_id}":
            assert req.headers["Authorization"] == "Bearer fake"
            return web.json_response(pending(request_id, peerId=peer, isContact=synced))
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        if path.endswith("/accept"):
            assert path == f"/contact-requests/{request_id}/accept" and req.method == "POST"
            posts.append(req.headers["Idempotency-Key"])
            assert await req.json() == {"expectedVersion": "new-version"}
            return web.json_response({}, status=503)
        if path == "/contact-mutations/by-idempotency-key":
            assert req.query["key"] == posts[0]
        else:
            assert path == "/operations/op-1"
        return web.json_response(
            contact_operation(
                "accept_request",
                requestId=request_id,
                peerId=peer,
                relationship="contact" if synced else "awaiting_contact_sync",
            )
        )

    try:
        adapter.client.api_url = adapter.admin_client.api_url = (await serve(native)) + "/v1"
        first = json.loads(await plugin.wechat_accept_friend_request(event, request_id))
        assert first["ok"] and "待微信同步" in first["message"]
        synced = True
        next_read = json.loads(await plugin.wechat_accept_friend_request(event, request_id))
        assert next_read["message"] == "已成功添加好友。" and next_read["operationId"] == "op-1"
        assert len(posts) == 1 and posts[0].startswith("astrbot-friend-")
    finally:
        await adapter.terminate()
