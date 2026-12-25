import asyncio

import pytest
from aiohttp import web
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Plain
from test_adapter import make_adapter, message, native_event, no_telemetry  # noqa: F401
from test_native_client import VALID_JPEG, media_asset


async def album_adapter(serve, tmp_path, *, count=2, thread="peer", size=2, **options):
    rows = {
        f"m{i}": message(
            id=f"m{i}",
            serverId=str(900 + i),
            type=3,
            body=None,
            threadId=thread,
            mediaGroup={"id": "album", "count": count, "type": 1},
        )
        for i in range(size)
    }

    async def album_server(default):
        async def handler(req):
            if req.path.endswith("/media"):
                mid = req.path.split("/")[-2]
                asset = media_asset("asset-1", accountId="a", message_id=mid, data=VALID_JPEG)
                return web.json_response({"items": [asset]})
            if "/messages/" in req.path:
                return web.json_response(rows[req.path.split("/")[-1]])
            return await default(req)

        return await serve(handler)

    adapter, queue, _, sent = await make_adapter(album_server, tmp_path, **options)
    return adapter, queue, list(rows.values()), sent


async def test_album_one_event_and_member_recall(serve, tmp_path):
    adapter, queue, rows, sent = await album_adapter(serve, tmp_path)
    try:
        for i, row in enumerate(rows, 1):
            await adapter.process_native_event(native_event(row, str(i)))
        event = await asyncio.wait_for(queue.get(), 4)
        assert len([x for x in event.get_messages() if isinstance(x, Image)]) == 2
        assert queue.empty() and adapter.state.cursor == "2"
        assert adapter.state.message_status("m1") == "no_reply"
        await adapter.process_native_event(
            {
                "kind": "message.recalled",
                "cursor": "3",
                "data": {"threadId": "peer", "serverId": "901", "messageId": "m1"},
            }
        )
        assert event.is_stopped()
        await event.send(MessageChain([Plain("stop")]))
        assert not sent
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("mode", ["disabled", "mention", "probability", "all"])
async def test_album_group_wake(serve, tmp_path, mode):
    from astrbot.api.message_components import At

    adapter, queue, rows, sent = await album_adapter(
        serve, tmp_path, thread="room@chatroom", group_reply_mode=mode
    )
    try:
        for i, row in enumerate(rows, 1):
            await adapter.process_native_event(native_event(row, str(i)))
        if mode in ("all", "probability"):
            event = await asyncio.wait_for(queue.get(), 3)
            wake = [At] if mode == "all" else []
            assert event.message_str == ""
            assert [type(c) for c in event.get_messages()] == [*wake, Image, Image]
        assert queue.empty() and not sent and not adapter._pending_albums
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("case", ["timeout", "sender", "off", "recall", "changed"])
async def test_album_boundaries(serve, tmp_path, case):
    adapter, queue, rows, sent = await album_adapter(
        serve,
        tmp_path,
        count=0 if case == "timeout" else 2,
        receive_albums=case != "off",
    )
    try:
        if case == "sender":
            rows[1]["senderId"] = "other"
        await adapter.process_native_event(native_event(rows[0]))
        if case == "recall":
            await adapter.process_native_event(
                {
                    "kind": "message.recalled",
                    "cursor": "2",
                    "data": {"threadId": "peer", "serverId": "900", "messageId": "m0"},
                }
            )
        else:
            await adapter.process_native_event(native_event(rows[1], "2"))
        await asyncio.gather(*adapter._media_tasks, return_exceptions=True)
        assert not adapter._pending_albums
        if case == "recall":
            assert queue.empty()
        elif case == "changed":
            event = queue.get_nowait()
            rows[1]["recall"] = {}
            with pytest.raises(ValueError):
                await event.send(MessageChain([Plain("stop")]))
        else:
            assert queue.qsize() == (1 if case == "timeout" else 2)
        assert not sent
    finally:
        await adapter.terminate()


async def test_private_photos_restart_wait_after_each_arrival(serve, tmp_path):
    adapter, queue, rows, _ = await album_adapter(serve, tmp_path, size=3)
    try:
        for i, row in enumerate(rows, 1):
            row.pop("mediaGroup")
            await adapter.process_native_event(native_event(row, str(i)))
            if i < 3:
                await asyncio.sleep(1.1)
        assert queue.empty()
        event = await asyncio.wait_for(queue.get(), 4)
        assert len([p for p in event.get_messages() if isinstance(p, Image)]) == 3
        assert queue.empty()
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("thread,size,expected", [("peer", 9, 1), ("room@chatroom", 2, 2)])
async def test_ungrouped_photo_limit_and_group_isolation(serve, tmp_path, thread, size, expected):
    adapter, queue, rows, _ = await album_adapter(
        serve, tmp_path, thread=thread, size=size, group_reply_mode="all"
    )
    try:
        for i, row in enumerate(rows, 1):
            row.pop("mediaGroup")
            await adapter.process_native_event(native_event(row, str(i)))
        await asyncio.wait_for(asyncio.gather(*adapter._media_tasks), 1.8)
        assert queue.qsize() == expected
        assert (
            len([p for p in queue.get_nowait().get_messages() if isinstance(p, Image)])
            == size // expected
        )
    finally:
        await adapter.terminate()


async def test_private_text_ends_photo_wait_and_stays_separate(serve, tmp_path):
    adapter, queue, rows, _ = await album_adapter(serve, tmp_path)
    try:
        rows[0].pop("mediaGroup")
        rows[1].pop("mediaGroup")
        rows[1].update(type=1, body="普通文本")
        await adapter.process_native_event(native_event(rows[0]))
        await adapter.process_native_event(native_event(rows[1], "2"))
        await asyncio.wait_for(asyncio.gather(*adapter._media_tasks), 1.5)
        events = [queue.get_nowait(), queue.get_nowait()]
        assert {e.message_str for e in events} == {"普通文本", ""}
    finally:
        await adapter.terminate()
