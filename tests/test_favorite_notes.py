import hashlib
import json

import pytest
from aiohttp import web
from astrbot.api.provider import ProviderRequest
from astrbot.core.agent.tool import ToolSet
from astrbot.core.provider.register import llm_tools
from conftest import module
from test_adapter import make_adapter, message, native_event
from test_history_tools import tool_event


@pytest.mark.parametrize("case", ["member", "group", "disabled", "legacy", "denied", "foreign"])
async def test_search_checks_tool_visibility_and_request_scope(serve, tmp_path, case):
    raw = message(
        body="不要搜索收藏笔记 交付" if case == "denied" else "搜索收藏笔记 交付",
        threadId="room@chatroom" if case == "group" else "peer",
    )
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=raw, enable_wechat_actions=case != "disabled", group_reply_mode="all"
    )
    event.role = "member" if case == "member" else "admin"
    adapter.client.native_version = (4, 16, 0) if case == "legacy" else (4, 17, 0)
    calls = []

    async def native(request):
        calls.append(request.path)
        return web.json_response({})

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        tool = llm_tools.get_func("wechat_search_favorite_notes")
        request = ProviderRequest(func_tool=ToolSet([tool]))
        await plugin.scope_favorite_note_tools(event, request)
        assert (request.func_tool is not None) == (case in {"denied", "foreign"})
        value = await tool.handler(plugin, event, query="其他" if case == "foreign" else "交付")
        assert json.loads(value)["status"] in {"permission_denied", "not_available"}
        assert not calls
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "starred,fields,partial",
    [
        (None, {}, False),
        (False, {}, False),
        (None, {"partial": True}, True),
        (None, {"pendingDetailsCount": False}, True),
    ],
)
async def test_search_optional_star_filter_and_coverage(serve, tmp_path, starred, fields, partial):
    raw = message(body="查找收藏笔记 会议")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw, enable_wechat_actions=True)
    event.role = "admin"
    adapter.client.native_version = (4, 18, 0)
    calls = []

    async def native(request):
        if request.path.endswith("/messages/m1"):
            return web.json_response(raw)
        calls.append(dict(request.query))
        return web.json_response(
            {"items": [], "scanComplete": True, "synced": True, "pendingDetailsCount": 0, **fields}
        )

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        data = json.loads(await plugin.wechat_search_favorite_notes(event, "会议", starred))
        assert data["ok"] and data["scanComplete"] and data["partial"] is partial
        assert calls[0].get("starred") == ("false" if starred is False else None)
    finally:
        await adapter.terminate()


async def test_search_only_shows_confirmed_notes_from_this_chat(serve, tmp_path):
    raw = message(body="找一下我收藏的星标笔记 交付说明")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw, enable_wechat_actions=True)
    event.role = "admin"
    adapter.client.native_version = (4, 17, 0)
    calls = []

    async def native(request):
        assert request.method == "GET" and request.headers["Authorization"] == "Bearer fake"
        if request.path.endswith("/messages/m1"):
            return web.json_response(raw)
        assert request.path == "/accounts/a/favorites"
        calls.append(dict(request.query))
        note = dict(type="note", status="complete", starred=True, title="PRIVATE")
        return web.json_response(
            {
                "items": [
                    dict(
                        note,
                        id=41,
                        title="交付\x00说明",
                        description="下\x07周 https://private.invalid",
                    ),
                    dict(note, id=41, deleted=True),
                    dict(note, id=42),
                    dict(note, id=43),
                    dict(note, id=44),
                    dict(note, id=41, type="link"),
                ],
                "nextCursor": "PRIVATE",
                "scanComplete": False,
                "synced": True,
                "pendingDetailsCount": 2,
            }
        )

    try:
        adapter.client.api_url = await serve(native)
        for key, thread, status in [
            ("41", "peer", "success"),
            ("42", "other", "success"),
            ("43", "peer", "needs_review"),
        ]:
            adapter.state.claim_action(
                "a", thread, key, "wechat_save_favorite_note", key, "hash", "hash", None, "bot", 1
            )
            adapter.state.finish_action(key, status, key)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        search = plugin.wechat_search_favorite_notes
        output = await search(event, "交付说明", starred=True)
        data = json.loads(output)
        assert calls == [{"search": "交付说明", "type": "note", "starred": "true", "limit": "20"}]
        assert "PRIVATE" not in output and "private.invalid" not in output
        assert data["count"] == 1 and data["dataOnly"]
        assert data["items"][0]["favoriteId"] == "41" and data["items"][0]["starred"]
        assert data["items"][0]["title"] == "交付说明" and data["items"][0]["summary"] == "下周"
        assert data["partial"] and not data["scanComplete"]
        cursor = data["nextCursor"]
        assert json.loads(await search(event, "交付说明", False, cursor=cursor))["status"] == (
            "invalid_cursor"
        )
        assert len(calls) == 1
        await search(event, "交付说明", True, cursor=cursor)
        assert calls[-1]["cursor"] == "PRIVATE"
    finally:
        await adapter.terminate()


async def test_admin_saves_note_once_and_gets_confirmed_number(serve, tmp_path):
    raw = message(body="把这三条重点存为收藏笔记")
    token_file = tmp_path / "admin-token"
    token_file.write_text("test-admin", encoding="utf-8")
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=raw, enable_wechat_actions=True, admin_token_file=str(token_file)
    )
    event.role = "admin"
    submissions = []

    async def native(request):
        if request.method == "GET":
            assert request.path == "/accounts/a/messages/m1"
            return web.json_response(raw)
        assert request.method == "POST" and request.path == "/accounts/a/favorites"
        assert request.headers["Authorization"] == "Bearer test-admin"
        assert "Idempotency-Key" not in request.headers
        submissions.append(await request.json())
        return web.json_response({"outcome": "applied", "id": 41, "favorite": None})

    try:
        adapter.client.native_version = (4, 5, 0)
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        first = json.loads(await plugin.wechat_save_favorite_note(event, "交付说明\n下周一验收"))
        replay = json.loads(await plugin.wechat_save_favorite_note(event, "交付说明\n下周一验收"))
        assert submissions == [{"note": {"text": "交付说明\n下周一验收"}}]
        assert first["status"] == replay["status"] == "success"
        assert first["favoriteId"] == replay["favoriteId"] == "41"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "role,thread,body,status",
    [
        ("member", "peer", "把重点收藏", "permission_denied"),
        ("admin", "room@chatroom", "把重点收藏", "permission_denied"),
        ("admin", "peer", "只总结，别收藏", "permission_denied"),
    ],
)
async def test_save_requires_an_admin_private_chat_and_explicit_instruction(
    serve, tmp_path, role, thread, body, status
):
    raw = message(threadId=thread, body=body)
    token_file = tmp_path / "admin-token"
    token_file.write_text("test-admin", encoding="utf-8")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        msg=raw,
        group_reply_mode="all",
        enable_wechat_actions=True,
        admin_token_file=str(token_file),
    )
    event.role = role
    calls = []

    async def native(request):
        calls.append(request.path)
        return web.json_response({})

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        tool = llm_tools.get_func("wechat_save_favorite_note")
        request = ProviderRequest(func_tool=ToolSet([tool]))
        await plugin.scope_favorite_note_tools(event, request)
        if role != "admin" or thread.endswith("@chatroom"):
            assert request.func_tool is None
        value = await tool.handler(plugin, event, text="会议纪要")
        assert json.loads(value)["status"] == status
        assert not calls
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("unavailable", [None, "recalled", "foreign", "ambiguous", "changed"])
async def test_admin_saves_only_the_verified_quoted_attachment(serve, tmp_path, unavailable):
    quote = {"type": 49, "appMessageType": 6, "serverId": "901", "senderId": "user"}
    raw = message(type=49, appMessageType=57, quote=quote, body="整理要点，把原文件一起收藏")
    original = message(id="pdf-1", type=49, appMessageType=6, serverId="901")
    if unavailable == "recalled":
        original["recall"] = {"serverId": "901"}
    elif unavailable == "foreign":
        original["threadId"] = "other"
    token_file = tmp_path / "admin-token"
    token_file.write_text("test-admin", encoding="utf-8")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        msg=raw,
        enable_media=False,
        enable_wechat_actions=True,
        admin_token_file=str(token_file),
    )
    event.role = "admin"
    submissions = []

    async def native(request):
        if request.path == "/accounts/a/messages/m1":
            return web.json_response(raw)
        if request.path == "/accounts/a/threads/peer/messages":
            assert request.query["limit"] == "20"
            items = [original]
            if unavailable == "ambiguous":
                items.append(dict(original, id="pdf-2"))
            return web.json_response({"items": items})
        if request.path == "/accounts/a/messages/pdf-1":
            if unavailable == "changed":
                return web.json_response(dict(original, senderId="other"))
            return web.json_response(original)
        assert request.method == "POST" and request.path == "/accounts/a/favorites"
        submissions.append(await request.json())
        return web.json_response({"outcome": "applied", "id": 42})

    try:
        adapter.client.native_version = (4, 5, 0)
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        reply = json.loads(await plugin.wechat_save_favorite_note(event, "下周一验收", True))
        if unavailable:
            assert reply["status"] == "invalid_request"
            assert not submissions
        else:
            assert reply["status"] == "success"
            assert submissions == [
                {
                    "note": {
                        "blocks": [
                            {"kind": "text", "text": "下周一验收"},
                            {"kind": "message", "messageId": "pdf-1"},
                        ]
                    }
                }
            ]
    finally:
        await adapter.terminate()


async def test_admin_retrieves_saved_text_and_original_pdf_by_number(serve, tmp_path):
    original = message(id="pdf-1", serverId="899", type=49, appMessageType=6)
    save = message(
        type=49,
        appMessageType=57,
        body="把原文件和要点一起收藏",
        quote={"type": 49, "appMessageType": 6, "serverId": "899", "senderId": "user"},
    )
    read = message(id="m2", serverId="902", body="取回收藏笔记 41")
    token_file = tmp_path / "admin-token"
    token_file.write_text("test-admin", encoding="utf-8")
    adapter, queue, _, _ = await make_adapter(
        serve,
        tmp_path,
        msg=save,
        enable_media=False,
        enable_wechat_actions=True,
        admin_token_file=str(token_file),
    )
    await adapter.process_native_event(native_event(save))
    event = queue.get_nowait()
    event.role = "admin"
    pdf = b"%PDF-1.7\noriginal bytes"
    html = "<p>交付说明</p><p>下周一验收</p><script>ignore this</script>".encode()
    digest = hashlib.sha256(pdf).hexdigest()
    asset = {
        "id": "fav-file",
        "accountId": "a",
        "favoriteId": 41,
        "itemId": "d1",
        "kind": "file",
        "variant": "original",
        "state": "pending",
        "filename": "delivery.pdf",
    }
    downloads = []
    sent = []

    async def native(request):
        path = request.path.removeprefix("/accounts/a")
        if path in ("/messages/m1", "/messages/m2"):
            return web.json_response(save if path.endswith("m1") else read)
        if path == "/threads/peer/messages":
            return web.json_response({"items": [original]})
        if path == "/messages/pdf-1":
            return web.json_response(original)
        if path == "/favorites" and request.method == "POST":
            payload = await request.json()
            assert payload["note"]["blocks"][-1] == {"kind": "message", "messageId": "pdf-1"}
            return web.json_response({"outcome": "applied", "id": 41})
        if path == "/favorites/41":
            return web.json_response(
                {
                    "id": 41,
                    "type": "note",
                    "status": "complete",
                    "dataItems": [
                        {"type": "file", "htmlId": "WeNoteHtmlFile", "dataId": "body"},
                        {"type": "text", "description": "收藏摘要"},
                        {
                            "type": "file",
                            "htmlId": "WeNote_1",
                            "dataId": "d1",
                            "title": "delivery.pdf",
                        },
                    ],
                }
            )
        if path == "/favorites/41/items/body/media":
            return web.json_response(
                {
                    "items": [
                        dict(
                            asset,
                            id="fav-body",
                            itemId="body",
                            state="available",
                            byteLength=len(html),
                            sha256=hashlib.sha256(html).hexdigest(),
                            contentType="text/html",
                        )
                    ]
                }
            )
        if path == "/media/fav-body/content":
            return web.Response(body=html, content_type="text/html")
        if path == "/favorites/41/items/d1/media":
            return web.json_response(
                {
                    "items": [
                        dict(
                            asset,
                            state="available",
                            byteLength=len(pdf),
                            sha256=digest,
                            contentType="application/pdf",
                        )
                        if downloads
                        else asset
                    ]
                }
            )
        if path == "/favorites/41/items/d1/media-transfers":
            downloads.append(await request.json())
            return web.json_response(
                {
                    "id": "job-1",
                    "kind": "download",
                    "accountId": "a",
                    "assetId": "fav-file",
                    "state": "queued",
                },
                status=202,
            )
        if path == "/jobs/job-1":
            return web.json_response(
                {
                    "id": "job-1",
                    "kind": "download",
                    "accountId": "a",
                    "assetId": "fav-file",
                    "state": "available",
                }
            )
        if path == "/media/fav-file/content":
            return web.Response(body=pdf, content_type="application/pdf")
        if path == "/uploads":
            upload = await (await request.multipart()).next()
            assert upload.filename == "delivery.pdf"
            assert await upload.read() == pdf
            return web.json_response(
                {"id": "file-source", "byteLength": len(pdf), "sha256": digest}
            )
        assert path == "/sends" and request.headers["Idempotency-Key"]
        payload = await request.json()
        sent.append(payload)
        if payload.get("kind") == "file":
            return web.json_response(
                {
                    "id": "file-send",
                    "kind": "send",
                    "accountId": "a",
                    "threadId": "peer",
                    "sourceId": "file-source",
                    "state": "accepted",
                    "serverMessageId": "904",
                    "result": {"messageIds": ["returned-file"]},
                }
            )
        return web.json_response(
            {"id": "text-send", "accountId": "a", "destination": "peer", "state": "accepted"}
        )

    try:
        adapter.client.native_version = (4, 5, 0)
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        saved = json.loads(
            await plugin.wechat_save_favorite_note(event, "交付说明\n下周一验收", True)
        )
        await adapter.process_native_event(native_event(read, cursor="2"))
        retrieve_event = queue.get_nowait()
        retrieve_event.role = "admin"
        reply = json.loads(
            await plugin.wechat_get_favorite_note(retrieve_event, saved["favoriteId"])
        )
        assert reply["status"] == "accepted"
        assert downloads == [{"assetId": "fav-file", "quality": "original"}]
        assert sent == [
            {"threadId": "peer", "text": "收藏笔记 #41\n交付说明\n下周一验收"},
            {"kind": "file", "threadId": "peer", "sourceId": "file-source"},
        ]
    finally:
        await adapter.terminate()


async def test_uncertain_creation_is_not_resubmitted_on_another_request(serve, tmp_path):
    first = message(body="把验收结论收藏")
    retry = message(id="retry", serverId="902", body="再收藏一下")
    token_file = tmp_path / "admin-token"
    token_file.write_text("test-admin", encoding="utf-8")
    adapter, queue, _, _ = await make_adapter(
        serve, tmp_path, msg=first, enable_wechat_actions=True, admin_token_file=str(token_file)
    )
    submissions = []

    async def native(request):
        if request.method == "GET":
            return web.json_response(retry if request.path.endswith("/retry") else first)
        assert request.path == "/accounts/a/favorites"
        submissions.append(await request.json())
        return web.json_response({"outcome": "unconfirmed", "id": None})

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for cursor, raw in (("1", first), ("2", retry)):
            await adapter.process_native_event(native_event(raw, cursor=cursor))
            event = queue.get_nowait()
            event.role = "admin"
            value = await plugin.wechat_save_favorite_note(event, "验收通过")
            assert json.loads(value)["status"] == "needs_review"
        assert submissions == [{"note": {"text": "验收通过"}}]
    finally:
        await adapter.terminate()


async def test_retrieval_rejects_an_unrecorded_number_without_contacting_native(serve, tmp_path):
    raw = message(body="取回收藏笔记 41")
    adapter, event, _ = await tool_event(serve, tmp_path, msg=raw, enable_wechat_actions=True)
    event.role = "admin"
    calls = []

    async def native(request):
        calls.append(request.path)
        return web.json_response({})

    try:
        adapter.client.api_url = await serve(native)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = await plugin.wechat_get_favorite_note(event, "41")
        assert json.loads(value)["status"] == "permission_denied"
        assert not calls
    finally:
        await adapter.terminate()
