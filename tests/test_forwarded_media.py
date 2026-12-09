import asyncio
import hashlib

import pytest
from aiohttp import web
from astrbot.api.message_components import Image, Reply
from test_adapter import make_adapter, message, native_event, no_telemetry  # noqa: F401
from test_native_client import VALID_JPEG
from test_pdf import PDF, UNIQUE, context_text, llm_context

ROOM = "room@chatroom"


def forwarded_message(items):
    return message(
        id="forwarded",
        threadId=ROOM,
        serverId="899",
        senderId="author",
        type=49,
        appMessageType=19,
        body="[Chat History] 排查记录\n小林: 这是现场记录",
        chatHistory={"title": "排查记录", "items": items, "truncated": False},
    )


async def forwarded_request(serve, tmp_path, original, text, media_handler, **options):
    msg = message(
        id="reply",
        threadId=ROOM,
        type=49,
        appMessageType=57,
        body="@bot\u2005" + text,
        mentions=options.pop("mentions", {"state": "known", "self": True}),
        quote={
            "serverId": original["serverId"],
            "senderId": original["senderId"],
            "type": 49,
            "appMessageType": 19,
            "state": "embedded",
        },
    )

    async def custom_serve(default_handler):
        async def handler(req):
            if req.path.endswith("/messages/forwarded"):
                return web.json_response(original)
            response = await media_handler(req)
            return response if response is not None else await default_handler(req)

        return await serve(handler)

    adapter, queue, _, sent = await make_adapter(custom_serve, tmp_path, msg, **options)
    adapter.client.poll_interval = 0.001
    await adapter.process_native_event(native_event(original))
    assert queue.empty()
    return adapter, queue, msg, sent


def item_asset(item_id, kind, data, *, filename=None, state="available"):
    return {
        "id": "asset",
        "accountId": "a",
        "messageId": "forwarded",
        "itemId": item_id,
        "kind": kind,
        "variant": "original",
        "state": state,
        "filename": filename,
        "byteLength": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


async def test_quoted_forwarded_image_downloads_only_the_selected_nested_item(serve, tmp_path):
    original = forwarded_message([
        {"id": "0", "kind": "image"},
        {"id": "1", "kind": "chat_history", "items": [{"id": "1_0", "kind": "image"}]},
    ])
    paths = []
    available = False

    async def media(req):
        nonlocal available
        if "/items/" in req.path:
            paths.append(req.path)
            assert "/items/1_0/" in req.path
            if req.method == "POST":
                assert await req.json() == {
                    "messageId": "forwarded", "quality": "original", "assetId": "asset"
                }
                return web.json_response(
                    {"id": "job", "kind": "download", "accountId": "a",
                     "assetId": "asset", "state": "queued"},
                    status=202,
                )
            state = "available" if available else "pending"
            asset = item_asset("1_0", "image", VALID_JPEG, state=state)
            return web.json_response({"items": [asset]})
        if req.path.endswith("/jobs/job"):
            available = True
            return web.json_response({
                "id": "job", "kind": "download", "accountId": "a",
                "assetId": "asset", "state": "available",
            })
        if req.path.endswith("/media/asset/content"):
            return web.Response(body=VALID_JPEG, content_type="image/jpeg")

    adapter, queue, msg, _ = await forwarded_request(
        serve, tmp_path, original, "看第2张截图", media
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        event = queue.get_nowait()
        assert any(isinstance(part, Image) for part in event.get_messages())
        reply = next(part for part in event.get_messages() if isinstance(part, Reply))
        assert reply.message_str == original["body"]
        assert [path.rsplit("/", 1)[-1] for path in paths] == [
            "media", "media-transfers", "media",
        ]
        assert adapter.state.cursor == "2"
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("title", ["说明.pdf", "说明", None])
async def test_quoted_forwarded_pdf_reuses_normal_pdf_context(serve, tmp_path, title):
    original = forwarded_message([
        {"id": "0", "kind": "file", "title": "报价.pdf", "fileExtension": "pdf"},
        {"id": "1", "kind": "file", "title": title, "fileExtension": "pdf"},
    ])
    available = title is not None
    transfers = []

    async def media(req):
        nonlocal available
        if "/items/" in req.path:
            assert "/items/1/" in req.path
            if req.method == "POST":
                transfers.append(req.path)
                assert await req.json() == {
                    "messageId": "forwarded", "quality": "original", "assetId": "asset"
                }
                available = True
                return web.json_response(
                    {
                        "id": "job", "kind": "download", "accountId": "a",
                        "assetId": "asset", "state": "available",
                    },
                    status=202,
                )
            state = "available" if available else "pending"
            return web.json_response({
                "items": [item_asset("1", "file", PDF, filename=title, state=state)],
            })
        if req.path.endswith("/media/asset/content"):
            return web.Response(body=PDF, content_type="application/pdf")

    filename = "未命名.pdf" if title is None else "说明.pdf"
    question = "读一下" + filename
    adapter, queue, msg, _ = await forwarded_request(serve, tmp_path, original, question, media)
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        event = queue.get_nowait()
        assert event.get_message_str() == question
        event = adapter.create_event(event.message_obj)
        _, context = await llm_context(event)
        assert UNIQUE in context_text(context)
        assert filename in context_text(context)
        assert len(transfers) == (1 if title is None else 0)
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "text,options,feedback",
    [
        ("这段对话的问题是什么？", {}, None),
        ("这段聊天里是谁说要看图片？", {}, None),
        ("帮我看图片", {}, "请指定"),
        ("读一下缺失.pdf", {}, "找不到"),
        ("看第2张图", {"enable_media": False}, None),
        (
            "看第2张图",
            {"mentions": {"state": "known", "self": False}, "group_reply_mode": "all"},
            None,
        ),
    ],
)
async def test_forwarded_media_needs_a_genuine_mention_and_an_unambiguous_request(
    serve, tmp_path, text, options, feedback
):
    original = forwarded_message([
        {"id": "0", "kind": "image"},
        {"id": "1", "kind": "image"},
        {"id": "2", "kind": "file", "title": "已有.pdf"},
    ])
    reads = []

    async def media(req):
        if "/items/" in req.path or "/media/" in req.path:
            reads.append(req.path)
            return web.Response(status=404)

    adapter, queue, msg, sent = await forwarded_request(
        serve, tmp_path, original, text, media, **options
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert not reads
        if feedback:
            assert queue.empty() and len(sent) == 1 and feedback in sent[0][1]["text"]
        else:
            assert not any(isinstance(part, Image) for part in queue.get_nowait().get_messages())
            assert not sent
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mismatch", ["asset_item", "job_asset", "job_item"])
async def test_forwarded_media_rejects_an_attachment_or_job_from_another_item(
    serve, tmp_path, mismatch
):
    original = forwarded_message([{"id": "0", "kind": "image"}])
    downloaded = []

    async def media(req):
        if req.path.endswith("/items/0/media"):
            asset = item_asset("1" if mismatch == "asset_item" else "0", "image", VALID_JPEG)
            if mismatch != "asset_item":
                asset["state"] = "pending"
            return web.json_response({"items": [asset]})
        if req.path.endswith("/items/0/media-transfers"):
            return web.json_response(
                {
                    "id": "job",
                    "accountId": "a",
                    "kind": "download",
                    "state": "available",
                    "assetId": "other" if mismatch == "job_asset" else "asset",
                    "itemId": "1" if mismatch == "job_item" else "0",
                },
                status=202,
            )
        if "/content" in req.path:
            downloaded.append(req.path)
            return web.Response(body=VALID_JPEG, content_type="image/jpeg")

    adapter, queue, msg, sent = await forwarded_request(
        serve, tmp_path, original, "看看这张图", media
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert not downloaded and queue.empty()
        assert len(sent) == 1
    finally:
        await adapter.terminate()


async def test_recall_of_forwarded_record_cancels_in_flight_attachment_read(serve, tmp_path):
    original = forwarded_message([{"id": "0", "kind": "image"}])
    reading = asyncio.Event()
    finish = asyncio.Event()

    async def media(req):
        if req.path.endswith("/items/0/media"):
            return web.json_response({"items": [item_asset("0", "image", VALID_JPEG)]})
        if req.path.endswith("/media/asset/content"):
            reading.set()
            await finish.wait()
            return web.Response(body=VALID_JPEG, content_type="image/jpeg")

    adapter, queue, msg, sent = await forwarded_request(
        serve, tmp_path, original, "看看这张图", media
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.wait_for(reading.wait(), 2)
        tasks = list(adapter._media_tasks)
        await adapter.process_native_event({
            "kind": "message.recalled",
            "cursor": "3",
            "data": {
                "threadId": ROOM,
                "serverId": original["serverId"],
                "messageId": original["id"],
            },
        })
        finish.set()
        await asyncio.gather(*tasks)
        assert queue.empty() and not sent
        assert adapter.state.cursor == "3"
        assert adapter.state.message_status(msg["id"]) == "no_reply"
    finally:
        finish.set()
        await adapter.terminate()


async def test_changed_forwarded_item_is_not_delivered_to_the_model(serve, tmp_path):
    original = forwarded_message([{"id": "0", "kind": "image"}])

    async def media(req):
        if req.path.endswith("/items/0/media"):
            return web.json_response({"items": [item_asset("0", "image", VALID_JPEG)]})
        if req.path.endswith("/media/asset/content"):
            original["chatHistory"]["items"][0]["kind"] = "video"
            return web.Response(body=VALID_JPEG, content_type="image/jpeg")

    adapter, queue, msg, sent = await forwarded_request(
        serve, tmp_path, original, "看看这张图", media
    )
    try:
        await adapter.process_native_event(native_event(msg, "2"))
        await asyncio.gather(*list(adapter._media_tasks))
        assert queue.empty() and not sent
        assert adapter.state.message_status(msg["id"]) == "no_reply"
    finally:
        await adapter.terminate()
