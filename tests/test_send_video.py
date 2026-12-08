"""Outbound video through AstrBot and the Native HTTP/SSE interface."""

import asyncio
import base64
import hashlib
from types import SimpleNamespace

import pytest
from aiohttp import web
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain, Reply, Video
from conftest import module
from test_adapter import message


def box(kind, payload):
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


# Only the container structure is needed here. The mock daemon owns decoding.
MOVIE_BOXES = box(b"moov", b"metadata") + box(b"mdat", b"media")
MP4 = box(b"ftyp", b"isom\0\0\0\0") + MOVIE_BOXES
MOV = box(b"ftyp", b"qt  \0\0\0\0") + MOVIE_BOXES


@pytest.fixture
async def native_video(serve, tmp_path):
    adapters = []

    async def start(thread="peer", **config):
        native = SimpleNamespace(
            requests=[],
            posts=[],
            uploads=[],
            lookup_keys=[],
            capabilities={
                "mediaKinds": ["image", "file", "video", "voice"],
                "mediaUploadMaxBytes": 536870912,
                "mediaSendMaxBytes": {"video": 536870912},
            },
            message=message(threadId=thread),
            quoted=message(id="m0", serverId="899", threadId=thread),
            outcome="accepted",
            upload_finished=None,
            before_quote_read=None,
            polling=asyncio.Event(),
        )
        pending_job = {
            "id": "video-job",
            "kind": "send",
            "accountId": "a",
            "threadId": thread,
            "sourceId": "video-source",
            "state": "accepted",
            "serverMessageId": "901",
            "result": {"profileProjection": "pending"},
        }

        async def handler(request):
            path = request.path.removeprefix("/v1/accounts/a")
            native.requests.append((request.method, path))
            if path == "/messages/m1":
                return web.json_response(native.message)
            if path == "/messages/m0":
                if native.before_quote_read and native.uploads:
                    await native.before_quote_read()
                return web.json_response(native.quoted)
            if path == "/capabilities":
                return web.json_response(native.capabilities)
            if path == "/uploads":
                form = await request.multipart()
                file = await form.next()
                data = bytes(await file.read())
                native.uploads.append(
                    (file.name, file.filename, file.headers["Content-Type"], data)
                )
                assert await form.next() is None
                if native.upload_finished:
                    native.upload_finished()
                return web.json_response(
                    {
                        "id": "video-source",
                        "byteLength": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    },
                    status=201,
                )
            if request.method == "POST" and path == "/sends":
                key = request.headers["Idempotency-Key"]
                body = await request.json()
                native.posts.append((key, body))
                if body.get("kind") != "video":
                    return web.json_response(
                        {
                            "id": "text-send",
                            "accountId": "a",
                            "destination": thread,
                            "state": "accepted",
                        }
                    )
                if native.outcome == "lost_response":
                    return web.json_response({}, status=503)
                return web.json_response(pending_job, status=202)
            if path == "/sends/by-idempotency-key":
                native.lookup_keys.append(request.query["key"])
                return web.json_response(pending_job)
            if path == "/jobs/video-job":
                native.polling.set()
                job = dict(pending_job)
                if native.outcome == "running":
                    return web.json_response({**job, "state": "running"})
                if native.outcome != "timeout":
                    job["result"] = {"profileProjection": "complete", "messageIds": ["out-1"]}
                if native.outcome == "wrong_receipt":
                    job["sourceId"] = "different-source"
                return web.json_response(job)
            return web.json_response({}, status=404)

        adapter = module("adapter").WeChatNativeAdapter(
            {
                "id": "native-a",
                "server_url": await serve(handler),
                "account_id": "a",
                "token": "fake",
                "group_reply_style": "plain",
                **config,
            },
            {},
            asyncio.Queue(),
            state_dir=tmp_path,
        )
        adapters.append(adapter)
        await adapter.client.open()
        adapter.bot_self_id = "bot"
        adapter.client.poll_interval = 0.001
        adapter.state.accept("1", "m1", thread, "900", "queued")
        converted = module("event").convert_message(native.message, adapter.native_config, "bot")
        event = module("event").WeChatNativeEvent(converted, adapter)
        return adapter, event, native

    yield start
    for adapter in adapters:
        await adapter.terminate()


async def test_video_waits_for_projected_receipt(native_video, tmp_path):
    adapter, event, native = await native_video()
    path = tmp_path / "短片.mp4"
    path.write_bytes(MP4)

    await event.send(MessageChain([Video.fromFileSystem(path)]))

    assert native.uploads == [("file", "video.mp4", "video/mp4", MP4)]
    [(key, payload)] = native.posts
    assert payload == {"threadId": "peer", "kind": "video", "sourceId": "video-source"}
    assert native.requests.index(("GET", "/capabilities")) < native.requests.index(
        ("POST", "/uploads")
    )
    assert ("GET", "/jobs/video-job") in native.requests
    assert adapter.state.send_record(key)["send_id"] == "video-job"
    assert adapter.state.message_status("m1") == "replied"


@pytest.mark.parametrize("proactive", [False, True])
async def test_group_video_keeps_text_order(native_video, proactive):
    thread = "group@chatroom"
    adapter, event, native = await native_video(thread)
    video = Video.fromBase64(base64.b64encode(MOV).decode())
    chain = MessageChain([Plain("before"), video, Plain("after")])
    if proactive:
        session = SimpleNamespace(session_id=f"a|group|{thread}", platform_id="native-a")
        await adapter.send_by_session(session, chain)
    else:
        await event.send(chain)

    assert [body.get("text", body.get("kind")) for _, body in native.posts] == [
        "before",
        "video",
        "after",
    ]
    assert native.posts[1][1] == {"threadId": thread, "kind": "video", "sourceId": "video-source"}
    assert native.uploads == [("file", "video.mov", "video/quicktime", MOV)]


@pytest.mark.parametrize("source", ["url", "data", "path"])
async def test_video_source_variants(native_video, tmp_path, public_image_url, source):
    _, event, native = await native_video()

    async def download(request):
        assert "Authorization" not in request.headers
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(MP4)
        return response

    if source == "url":
        video = Video(file="", url=await public_image_url(download))
    elif source == "data":
        video = Video(file="data:video/mp4;base64," + base64.b64encode(MP4).decode())
    else:
        path = tmp_path / "local.mp4"
        path.write_bytes(MP4)
        video = Video(file="", path=str(path))

    await event.send(MessageChain([video]))

    assert native.uploads == [("file", "video.mp4", "video/mp4", MP4)]


async def test_video_above_default_sends_with_higher_configured_limit(native_video, tmp_path):
    _, event, native = await native_video(video_max_mb=26)
    path = tmp_path / "large.mp4"
    data = MP4 + box(b"free", bytes(26 * 1024 * 1024 - len(MP4) - 8))
    path.write_bytes(data)

    await event.send(MessageChain([Video.fromFileSystem(path)]))

    assert native.uploads == [("file", "video.mp4", "video/mp4", data)]
    assert native.posts[0][1]["kind"] == "video"


@pytest.mark.parametrize("limit", ["upload", "video", "default", "configured"])
async def test_video_size_limits_stop_before_upload(native_video, tmp_path, limit):
    config = {} if limit == "default" else {"video_max_mb": 1}
    _, event, native = await native_video(**config)
    path = tmp_path / "big.mp4"
    path.write_bytes(MP4)
    if limit == "upload":
        native.capabilities["mediaUploadMaxBytes"] = len(MP4) - 1
    elif limit == "video":
        native.capabilities["mediaSendMaxBytes"]["video"] = len(MP4) - 1
    else:
        with path.open("r+b") as stream:
            stream.truncate((25 if limit == "default" else 1) * 1024 * 1024 + 1)

    with pytest.raises(ValueError, match="超过大小限制"):
        await event.send(MessageChain([Video.fromFileSystem(path)]))

    assert not native.uploads and not native.posts


async def test_video_checks_running_daemon_capability(native_video):
    _, event, native = await native_video()
    native.capabilities["mediaKinds"].remove("video")

    with pytest.raises(ValueError, match="未提供视频发送能力"):
        await event.send(MessageChain([Video.fromBase64(base64.b64encode(MP4).decode())]))

    assert not native.uploads and not native.posts


@pytest.mark.parametrize(
    "data",
    [
        b"not a video",
        MP4[:-1],
        box(b"ftyp", b"isom\0\0\0\0"),
        box(b"ftyp", b"avis\0\0\0\0avisiso8") + MOVIE_BOXES,
    ],
)
async def test_invalid_video_container_is_rejected(native_video, tmp_path, data):
    _, event, native = await native_video()
    path = tmp_path / "fake.mp4"
    path.write_bytes(data)

    with pytest.raises(ValueError, match="有效的 MP4 或 MOV"):
        await event.send(MessageChain([Video.fromFileSystem(path)]))

    assert not native.uploads and not native.posts


@pytest.mark.parametrize("redirect", [False, True])
async def test_video_url_rejects_private_addresses(native_video, public_image_url, redirect):
    _, event, native = await native_video()
    url = "http://127.0.0.1/media.mp4"
    if redirect:

        async def download(_):
            raise web.HTTPFound("http://127.0.0.1/media.mp4")

        url = await public_image_url(download)

    with pytest.raises(ValueError, match="公网"):
        await event.send(MessageChain([Video.fromURL(url)]))

    assert not native.uploads and not native.posts


async def test_video_stream_without_content_length_honors_limit(native_video, public_image_url):
    _, event, native = await native_video()
    native.capabilities["mediaSendMaxBytes"]["video"] = len(MP4) - 1

    async def download(request):
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(MP4)
        return response

    with pytest.raises(ValueError, match="超过大小限制"):
        await event.send(MessageChain([Video.fromURL(await public_image_url(download))]))

    assert not native.uploads and not native.posts


@pytest.mark.parametrize("target", ["source", "quote"])
async def test_recall_during_video_upload_blocks_video_submit(native_video, target):
    _, event, native = await native_video()
    recalled = native.quoted if target == "quote" else native.message
    native.upload_finished = lambda: recalled.update(recall={"state": "recalled"})
    video = Video.fromBase64(base64.b64encode(MP4).decode())
    parts = [Reply(id="m0"), Plain("before"), video] if target == "quote" else [video]

    with pytest.raises(ValueError, match="撤回|失效"):
        await event.send(MessageChain(parts))

    assert len(native.uploads) == 1
    assert all(body.get("kind") != "video" for _, body in native.posts)


async def test_source_recall_during_final_quote_read_blocks_video(native_video):
    adapter, event, native = await native_video()

    async def recall_source():
        await adapter.process_native_event(
            {
                "cursor": "2",
                "kind": "message.recalled",
                "data": {"messageId": "m1", "threadId": "peer", "serverId": "900"},
            }
        )

    native.before_quote_read = recall_source
    video = Video.fromBase64(base64.b64encode(MP4).decode())

    with pytest.raises(ValueError, match="回复来源已撤回"):
        await event.send(MessageChain([Reply(id="m0"), Plain("before"), video]))

    assert len(native.uploads) == 1
    assert [body["text"] for _, body in native.posts] == ["before"]
    assert adapter.state.message_status("m1") == "recalled"


async def test_video_preparation_failure_preserves_partial_reply(native_video):
    adapter, event, native = await native_video()
    native.capabilities["mediaSendMaxBytes"]["video"] = len(MP4) - 1
    video = Video.fromBase64(base64.b64encode(MP4).decode())

    with pytest.raises(ValueError, match="超过大小限制"):
        await event.send(MessageChain([Plain("before"), video, Plain("after")]))

    assert not native.uploads
    assert [body["text"] for _, body in native.posts] == ["before"]
    assert adapter.state.message_status("m1") == "partial"


async def test_lost_video_submission_looks_up_original_key(native_video):
    adapter, event, native = await native_video()
    native.outcome = "lost_response"

    await event.send(MessageChain([Video.fromBase64(base64.b64encode(MP4).decode())]))

    [(key, _)] = native.posts
    assert len(native.uploads) == 1
    assert native.lookup_keys == [key]
    assert adapter.state.send_record(key)["state"] == "accepted"


@pytest.mark.parametrize("outcome", ["timeout", "wrong_receipt"])
async def test_unconfirmed_video_keeps_receipt_and_stops_chain(native_video, outcome):
    adapter, event, native = await native_video()
    native.outcome = outcome
    adapter.client.video_send_timeout = 0.25
    video = Video.fromBase64(base64.b64encode(MP4).decode())

    with pytest.raises(module("native_client").SendError) as error:
        await event.send(MessageChain([Plain("before"), video, Plain("after")]))

    assert error.value.state == (
        "receipt_identity_mismatch" if outcome == "wrong_receipt" else "status_unavailable"
    )
    assert [body.get("text", body.get("kind")) for _, body in native.posts] == ["before", "video"]
    send = adapter.state.send_record(native.posts[1][0])
    assert (send["state"], send["send_id"]) == ("needs_review", "video-job")
    assert adapter.state.message_status("m1") == "partial"


async def test_shutdown_cancels_video_polling_and_keeps_job(native_video, tmp_path):
    adapter, event, native = await native_video()
    native.outcome = "running"
    video = Video.fromBase64(base64.b64encode(MP4).decode())
    sending = asyncio.create_task(event.send(MessageChain([video, Plain("after")])))
    async with asyncio.timeout(2):
        await native.polling.wait()

    state = module("state")
    path = state.state_path(tmp_path, adapter.native_config.api_url, "a", "native-a")
    await adapter.terminate()

    with pytest.raises(asyncio.CancelledError):
        await sending
    [(key, body)] = native.posts
    assert body["kind"] == "video"
    reopened = state.StateStore(path)
    try:
        send = reopened.send_record(key)
        assert (send["state"], send["send_id"]) == ("needs_review", "video-job")
    finally:
        reopened.close()
