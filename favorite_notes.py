"""Save and retrieve WeChat Favorites notes in the requesting admin's private chat."""

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from html.parser import HTMLParser

from astrbot.api.event import MessageChain

from .config import MAX_IMAGE_BYTES, MAX_PDF_BYTES
from .native_client import (
    MediaError,
    NativeAPIError,
    SendError,
    validate_image_bytes,
    validate_pdf_bytes,
)
from .tool_support import (
    ToolError,
    context,
    encode,
    error_result,
    find_quoted_message,
    is_native_event,
    page_args,
    result,
)

SAVE_FAVORITE_NOTE = "wechat_save_favorite_note"
GET_FAVORITE_NOTE = "wechat_get_favorite_note"
SEARCH_FAVORITE_NOTES = "wechat_search_favorite_notes"
FAVORITE_NOTE_TOOLS = {SAVE_FAVORITE_NOTE, GET_FAVORITE_NOTE, SEARCH_FAVORITE_NOTES}
MIN_NATIVE_VERSION = (4, 5, 0)
SAVE_REQUEST = re.compile(r"收藏|(?:保存|存)[为成到]?(?:一条)?笔记")
DECLINE_SAVE = re.compile(
    r"(?:别|勿|不要|不用|暂不|无需|禁止)(?:再|先|去|把.*)?\s*(?:收藏|保存|存为)"
)
GET_REQUEST = re.compile(r"取回|读取|查看|打开|找回|发给我")
DECLINE_GET = re.compile(r"(?:别|勿|不要|不用|暂不|无需)\s*(?:取回|读取|查看|打开|找回|发给我)")
MAX_NOTE_TEXT_BYTES = 12 * 1024
MAX_NOTE_HTML_BYTES = 128 * 1024
UNAVAILABLE_ATTACHMENT = "引用的图片或文件不可用，请重新发送并引用原消息。"


def favorite_context(event):
    if not is_native_event(event):
        raise ToolError("permission_denied")
    ctx = context(event, account_admin=True, write=True)
    if ctx.thread.endswith("@im.chatroom"):
        raise ToolError("permission_denied")
    version = ctx.adapter.client.native_version
    if version is not None and version < MIN_NATIVE_VERSION:
        raise ToolError("not_available", "favorite_version")
    if not callable(getattr(ctx.adapter.client, "favorite_note", None)):
        raise ToolError("not_available", "favorite_restart_required")
    return ctx


def supports_note_search(client):
    return (client.native_version or ()) >= (4, 17, 0) and callable(
        getattr(client, "search_favorite_notes", None)
    )


def _note_preview(value):
    if not isinstance(value, str):
        return ""
    text = "".join(c for c in value if c.isspace() or unicodedata.category(c) != "Cc")
    text = re.sub(r"(?i)(?:[a-z]{1,16}://|www\.)\S+", "", text)
    return " ".join(text.split())[:100]


async def search_favorite_notes(event, query, starred, limit, cursor):
    try:
        ctx = favorite_context(event)
        adapter = ctx.adapter
        if not supports_note_search(adapter.client):
            raise ToolError("not_available", "favorite_search_version")
        page_args(limit, cursor)
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query.strip().encode()) > 256
            or not query.strip().isprintable()
            or (starred is not None and type(starred) is not bool)
        ):
            raise ToolError("invalid_request")
        query = query.strip()
        prompt = event.message_obj.raw_message.get("body")
        if (
            not isinstance(prompt, str)
            or query not in prompt
            or not re.search(r"收藏|笔记", prompt)
            or not re.search(r"搜|找|查|检索", prompt)
            or re.search(
                r"(?:别|勿|不要|不用|暂不|无需|禁止)\s*(?:再|去)?(?:搜|找|查|检索)", prompt
            )
        ):
            raise ToolError("permission_denied", "favorite_search_request_required")
        binding = (ctx.account, ctx.thread, SEARCH_FAVORITE_NOTES, query, starred, limit)
        native_cursor, page = adapter.history.cursor(cursor, binding)
        data = await adapter.client.search_favorite_notes(query, starred, limit, native_cursor)
        await _current_message(ctx)
        rows = data.get("items")
        if not isinstance(rows, list) or len(rows) > limit:
            raise ToolError("not_available", "favorite_page_invalid")
        items = []
        for row in rows:
            if not isinstance(row, dict) or row.get("type") != "note":
                continue
            number, star = row.get("id"), row.get("starred")
            if (
                type(number) is not int
                or not 0 < number <= 2**32 - 1
                or row.get("status") != "complete"
                or row.get("deleted") is True
                or (starred is not None and star is not starred)
                or not adapter.state.confirmed_action(
                    ctx.account, ctx.thread, SAVE_FAVORITE_NOTE, adapter.bot_self_id, str(number)
                )
            ):
                continue
            items.append(
                {
                    "favoriteId": str(number),
                    "title": _note_preview(row.get("title")),
                    "summary": _note_preview(row.get("description")),
                    "starred": star if type(star) is bool else None,
                }
            )
        following = adapter.history.next_cursor(data.get("nextCursor"), binding, page)
        complete = data.get("scanComplete") is True
        pending = data.get("pendingDetailsCount")
        return encode(
            result(
                SEARCH_FAVORITE_NOTES,
                "success",
                items=items,
                count=len(items),
                dataOnly=True,
                nextCursor=following,
                truncated=bool(data.get("nextCursor") and not following),
                scanComplete=complete,
                partial=(
                    not complete
                    or data.get("partial") is True
                    or data.get("synced") is not True
                    or type(pending) is not int
                    or pending != 0
                ),
            )
        )
    except Exception as error:
        return encode(error_result(SEARCH_FAVORITE_NOTES, error))


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def _saved_result(row):
    fields = {"favoriteId": row["operation_id"]} if row["status"] == "success" else {}
    return result(SAVE_FAVORITE_NOTE, row["status"], **fields)


async def _current_message(ctx):
    raw = ctx.event.message_obj.raw_message
    current = await ctx.adapter.client.message(ctx.message_id)
    if (
        current.get("recall") is not None
        or current.get("deleted") is True
        or any(
            current.get(key) != raw.get(key)
            for key in (
                "id",
                "accountId",
                "threadId",
                "senderId",
                "serverId",
                "direction",
                "body",
                "quote",
            )
        )
        or favorite_context(ctx.event) != ctx
    ):
        raise ToolError("permission_denied")
    return current


async def _quoted_attachment(ctx, reference):
    unavailable = ToolError("invalid_request", "favorite_attachment_unavailable")
    if not isinstance(reference, dict):
        raise unavailable
    server_id, sender = reference.get("serverId"), reference.get("senderId")
    if (
        not isinstance(server_id, str)
        or not server_id
        or not isinstance(sender, str)
        or not sender
        or reference.get("type") not in (3, 49)
        or reference.get("state") == "recalled"
    ):
        raise unavailable

    original = await find_quoted_message(
        ctx,
        reference,
        limit=20,
        accept=lambda item: item["type"] == 3 or item.get("appMessageType") == 6,
    )
    if original is None:
        raise unavailable
    return original["id"]


async def save_favorite_note(event, text, include_quote):
    from .adapter import track_send_task

    try:
        ctx = favorite_context(event)
        raw = event.message_obj.raw_message
        prompt = raw.get("body")
        if (
            not isinstance(prompt, str)
            or not SAVE_REQUEST.search(prompt)
            or DECLINE_SAVE.search(prompt)
        ):
            raise ToolError("permission_denied", "favorite_save_request_required")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text.encode()) > MAX_NOTE_TEXT_BYTES
            or any(len(line) > 10_000 for line in text.splitlines())
            or any(char not in "\r\n\t" and unicodedata.category(char) == "Cc" for char in text)
            or type(include_quote) is not bool
        ):
            raise ToolError("invalid_request")
        adapter = ctx.adapter
        admin = adapter.admin_client
        if admin is None or admin.account_id != ctx.account:
            raise ToolError("configuration_error", "favorite_admin_token")
        async with track_send_task(adapter), adapter.loop_guard.gate(ctx.thread):
            store = adapter.state
            if favorite_context(event) != ctx:
                raise ToolError("permission_denied")
            existing = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
            if existing:
                if (
                    existing["action"] != SAVE_FAVORITE_NOTE
                    or existing["own_sender"] != adapter.bot_self_id
                ):
                    raise ToolError("needs_review")
                return encode(_saved_result(existing))
            note = {"text": text.strip()}
            await admin.open()
            current = await _current_message(ctx)
            if include_quote:
                reference = current.get("quote")
                attachment_id = await _quoted_attachment(ctx, reference)
                await _current_message(ctx)
                if (
                    favorite_context(event) != ctx
                    or store.is_recalled(ctx.thread, reference["serverId"])
                    or store.message_status(attachment_id) == "recalled"
                    or event.get_extra("wechat_native_quote_invalidated")
                ):
                    raise ToolError("invalid_request", "favorite_attachment_unavailable")
                note = {
                    "blocks": [
                        {"kind": "text", "text": text.strip()},
                        {"kind": "message", "messageId": attachment_id},
                    ]
                }
            digest = _digest(note)
            previous = store.recent_action(
                ctx.account, ctx.thread, SAVE_FAVORITE_NOTE, target=digest
            )
            if previous and previous["status"] == "needs_review":
                raise ToolError("needs_review")
            key = "astrbot-favorite-" + _digest([ctx.account, ctx.thread, ctx.message_id])
            if not store.claim_action(
                ctx.account,
                ctx.thread,
                ctx.message_id,
                SAVE_FAVORITE_NOTE,
                key,
                digest,
                digest,
                raw.get("serverId"),
                adapter.bot_self_id,
                time.time(),
            ):
                raise ToolError("needs_review")
            try:
                receipt = await admin.add_favorite_note(note)
            except NativeAPIError as error:
                if 400 <= error.status < 500 and error.status not in (408, 429):
                    store.finish_action(key, "failed")
                    return encode(error_result(SAVE_FAVORITE_NOTE, error))
                raise ToolError("needs_review") from None
            favorite_id, favorite = receipt.get("id"), receipt.get("favorite")
            if (
                receipt.get("outcome") == "applied"
                and type(favorite_id) is int
                and 0 < favorite_id <= 2**32 - 1
                and (
                    favorite is None
                    or isinstance(favorite, dict)
                    and favorite.get("id") == favorite_id
                    and favorite.get("type") == "note"
                )
            ):
                store.finish_action(key, "success", str(favorite_id))
                return encode(result(SAVE_FAVORITE_NOTE, "success", favoriteId=str(favorite_id)))
            if receipt.get("outcome") == "refused":
                store.finish_action(key, "failed")
                return encode(result(SAVE_FAVORITE_NOTE, "failed"))
            raise ToolError("needs_review")
    except (ToolError, NativeAPIError) as error:
        response = error_result(SAVE_FAVORITE_NOTE, error)
        if isinstance(error, ToolError) and error.reason == "favorite_attachment_unavailable":
            response["message"] = UNAVAILABLE_ATTACHMENT
        return encode(response)


def _note_items(note, favorite_id):
    if type(note.get("id")) is not int or note["id"] != favorite_id or note.get("type") != "note":
        raise ToolError("not_available", "favorite_note_mismatch")
    if note.get("status") == "pending":
        raise ToolError("pending", "favorite_note_sync")
    items = note.get("dataItems")
    if note.get("status") != "complete" or not isinstance(items, list) or len(items) > 32:
        raise ToolError("not_available", "favorite_note_incomplete")
    items = [item for item in items if isinstance(item, dict)]
    summary = "\n".join(
        item["description"]
        for item in items
        if item.get("type") == "text" and isinstance(item.get("description"), str)
    ).strip()
    body = next((item for item in items if item.get("htmlId") == "WeNoteHtmlFile"), None)
    attachments = [
        item
        for item in items
        if item.get("type") in ("image", "file") and item.get("htmlId") != "WeNoteHtmlFile"
    ]
    return body, summary, attachments


class _NoteTextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden_tag = None

    def handle_starttag(self, tag, attrs):
        if self.hidden_tag is None:
            if tag in {"head", "script", "style", "object"}:
                self.hidden_tag = tag
            elif tag == "br":
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == self.hidden_tag:
            self.hidden_tag = None
        elif self.hidden_tag is None and tag in {"p", "div", "li"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.hidden_tag is None:
            self.parts.append(data)


async def _note_text(client, favorite_id, body, summary):
    text = ""
    data_id = body.get("dataId") if body else None
    if isinstance(data_id, str) and 0 < len(data_id) <= 512:
        try:
            data, content_type, _ = await client.favorite_attachment(
                favorite_id,
                data_id,
                "file",
                max_bytes=MAX_NOTE_HTML_BYTES,
            )
            if content_type in {"text/html", "application/octet-stream"}:
                parser = _NoteTextParser()
                parser.feed(data.decode("utf-8-sig"))
                parser.close()
                text = "".join(parser.parts).strip()
        except (MediaError, NativeAPIError, TimeoutError, ValueError):
            pass
    if not text:
        if not summary:
            raise ToolError("not_available", "favorite_note_body_unavailable")
        text = "[正文暂时无法取回，以下为收藏摘要]\n" + summary
    text = "".join(
        char for char in text if char in "\r\n\t" or unicodedata.category(char) != "Cc"
    ).encode()
    if len(text) > MAX_NOTE_TEXT_BYTES:
        return text[:MAX_NOTE_TEXT_BYTES].decode(errors="ignore") + "\n[笔记正文已截断]"
    return text.decode()


async def _download_attachment(client, favorite_id, item):
    data_id = item.get("dataId")
    if not isinstance(data_id, str) or not 0 < len(data_id) <= 512:
        raise MediaError("unavailable")
    max_bytes = MAX_IMAGE_BYTES if item["type"] == "image" else MAX_PDF_BYTES
    data, content_type, asset_name = await client.favorite_attachment(
        favorite_id,
        data_id,
        item["type"],
        max_bytes=max_bytes,
    )
    filename = item.get("title") or asset_name
    if not isinstance(filename, str):
        filename = ""
    filename = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", filename).strip(" .")
    if item["type"] == "image":
        content_type = await asyncio.to_thread(validate_image_bytes, data)
        suffix = {
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/gif": "gif",
            "image/webp": "webp",
        }[content_type]
        filename = f"favorite-{favorite_id}.{suffix}"
    elif (
        content_type == "application/pdf"
        or filename.lower().endswith(".pdf")
        or item.get("format") == "pdf"
    ):
        content_type = validate_pdf_bytes(data)
        if not filename.lower().endswith(".pdf"):
            filename = f"favorite-{favorite_id}.pdf"
    else:
        content_type = "application/octet-stream"
    return filename[:120] or f"favorite-{favorite_id}.bin", content_type, data


def _retrieved_result(status, favorite_id):
    fields = {"favoriteId": favorite_id}
    if status == "accepted":
        fields["message"] = "Native 已受理向当前私聊发送收藏笔记。"
    return encode(result(GET_FAVORITE_NOTE, status, **fields))


async def _send_note(ctx, favorite_id, text, attachment):
    adapter, event = ctx.adapter, ctx.event
    store = adapter.state
    async with adapter.loop_guard.gate(ctx.thread):
        current = await _current_message(ctx)
        key = "astrbot-favorite-read-" + _digest([ctx.account, ctx.thread, ctx.message_id])
        if not store.claim_action(
            ctx.account,
            ctx.thread,
            ctx.message_id,
            GET_FAVORITE_NOTE,
            key,
            _digest(favorite_id),
            favorite_id,
            current.get("serverId"),
            adapter.bot_self_id,
            time.time(),
        ):
            raise ToolError("needs_review")
        chain = MessageChain().message(f"收藏笔记 #{favorite_id}\n{text}")
        try:
            sent = await adapter._send_chain(
                ctx.thread,
                chain,
                source=current,
                event=event,
                favorite_attachment=attachment,
            )
        except (NativeAPIError, SendError, ValueError):
            if store.message_status(ctx.message_id) == "failed":
                store.finish_action(key, "failed")
                raise ToolError("failed", "favorite_reply_failed") from None
            raise ToolError("needs_review", "favorite_reply_unconfirmed") from None
        if not sent or store.message_status(ctx.message_id) != "replied":
            raise ToolError("needs_review", "favorite_reply_unconfirmed")
        store.finish_action(key, "accepted")
        event.stop_event()
        return _retrieved_result("accepted", favorite_id)


async def get_favorite_note(event, favorite_id):
    from .adapter import track_send_task

    try:
        ctx = favorite_context(event)
        if (
            not isinstance(favorite_id, str)
            or re.fullmatch(r"[1-9][0-9]{0,9}", favorite_id) is None
            or int(favorite_id) > 2**32 - 1
        ):
            raise ToolError("invalid_request")
        raw = event.message_obj.raw_message
        prompt = raw.get("body")
        if (
            not isinstance(prompt, str)
            or not GET_REQUEST.search(prompt)
            or DECLINE_GET.search(prompt)
            or favorite_id not in re.findall(r"[0-9]+", prompt)
        ):
            raise ToolError("permission_denied", "favorite_get_request_required")
        adapter, number = ctx.adapter, int(favorite_id)
        store = adapter.state
        async with track_send_task(adapter):
            if favorite_context(event) != ctx or not store.confirmed_action(
                ctx.account,
                ctx.thread,
                SAVE_FAVORITE_NOTE,
                adapter.bot_self_id,
                favorite_id,
            ):
                raise ToolError("permission_denied", "favorite_note_not_owned")
            previous = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
            if previous:
                if (
                    previous["action"] != GET_FAVORITE_NOTE
                    or previous["target"] != favorite_id
                    or previous["own_sender"] != adapter.bot_self_id
                ):
                    raise ToolError("needs_review")
                return _retrieved_result(previous["status"], favorite_id)
            body, summary, items = _note_items(await adapter.client.favorite_note(number), number)
            attachment = None
            async with adapter._media_semaphore:
                text = await _note_text(adapter.client, number, body, summary)
                if len(items) == 1:
                    try:
                        attachment = await _download_attachment(adapter.client, number, items[0])
                    except (MediaError, NativeAPIError, TimeoutError):
                        pass
            if items and attachment is None:
                text += "\n[原附件暂时无法取回]"
            return await _send_note(ctx, favorite_id, text, attachment)
    except (ToolError, NativeAPIError) as error:
        return encode(error_result(GET_FAVORITE_NOTE, error))
