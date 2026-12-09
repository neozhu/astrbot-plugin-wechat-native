"""Start and count native WeChat Group Notes in the current group."""

import hashlib
import json
import re
import unicodedata

from .event import has_real_mention
from .native_client import NativeAPIError, SendError
from .tool_support import ToolError, context, encode, error_result, identity, result

START_NOTE = "wechat_start_group_note"
NOTE_STATS = "wechat_group_note_stats"
GROUP_NOTE_TOOLS = {START_NOTE, NOTE_STATS}
STARTER_ENTRY = "请按格式参与接龙。"
MAX_HISTORY_PAGES = 4
HISTORY_PAGE_SIZE = 50
MAX_NATIVE_ENTRIES = 200
NUMERAL = r"[0-9０-９]{1,4}|[一二两三四五六七八九十]{1,3}"
PEOPLE = re.compile(rf"(?<![\d.,．，−－-])({NUMERAL})\s*(?:个?人|位)")
PEOPLE_LABEL = re.compile(rf"人数\s*[：:]\s*({NUMERAL})\s*[。！!]?$")
UNCERTAIN_PEOPLE = re.compile(
    rf"(?:约|第|至少|最多)\s*(?:{NUMERAL})|大概|左右|可能|待定|暂定|不去|不参加|取消"
    rf"|(?:{NUMERAL})\s*[-~～–—/到至]\s*(?:{NUMERAL})"
)
CHINESE_DIGITS = dict(zip("一二三四五六七八九", range(1, 10), strict=True)) | {"两": 2}


def group_note_context(event):
    ctx = context(event, group=True, send=True)
    if not has_real_mention(event.message_obj.raw_message):
        raise ToolError("permission_denied")
    return ctx


def _note_text(value, limit, *, required=False, multiline=False):
    if not isinstance(value, str):
        raise ToolError("invalid_request")
    value = value.strip()
    if (
        (required and not value)
        or len(value) > limit
        or "]]>" in value
        or any(unicodedata.category(c) == "Cc" and not (multiline and c == "\n") for c in value)
    ):
        raise ToolError("invalid_request")
    return value


async def _check_request(ctx):
    current = await ctx.adapter.client.message(ctx.message_id)
    source = ctx.event.message_obj.raw_message
    group_note_context(ctx.event)
    if (
        any(
            current.get(field) != source.get(field)
            for field in ("id", "accountId", "threadId", "senderId", "serverId", "direction")
        )
        or not has_real_mention(current)
        or current.get("recall") is not None
        or ctx.event.get_extra("wechat_native_quote_invalidated")
    ):
        raise ToolError("permission_denied")
    quote = source.get("quote")
    if isinstance(quote, dict):
        live_quote = current.get("quote")
        if (
            not isinstance(live_quote, dict)
            or live_quote.get("state") == "recalled"
            or live_quote.get("serverId") != quote.get("serverId")
        ):
            raise ToolError("permission_denied")


def _start_result(status, *, replayed=False):
    if status == "accepted":
        message = "这条请求原有的接龙已获微信受理。" if replayed else "微信已接受原生接龙。"
        return result(START_NOTE, status, message=message, replayed=replayed)
    return result(START_NOTE, status)


async def _start(ctx, title, entry_format, extra):
    from .adapter import track_send_task

    title = _note_text(title, 200, required=True)
    entry_format = _note_text(entry_format, 200)
    extra = _note_text(extra, 2000, multiline=True)
    adapter = ctx.adapter
    async with track_send_task(adapter), adapter.loop_guard.gate(ctx.thread), adapter._send_lock:
        ctx = group_note_context(ctx.event)
        key_fields = [
            ctx.account, adapter.meta().id, adapter.bot_self_id, ctx.thread, ctx.message_id
        ]
        key = "astrbot-group-note-" + hashlib.sha256(json.dumps(key_fields).encode()).hexdigest()
        store = adapter.state
        previous = store.send_record(key)
        if previous and previous["state"] in {"accepted", "failed"}:
            return _start_result(previous["state"], replayed=True)
        if not previous:
            await _check_request(ctx)
            store.begin_send(key, ctx.message_id, ctx.thread)
        send_id = previous["send_id"] if previous else None
        try:
            if previous:
                receipt = await adapter.client.send_intent_receipt(ctx.thread, key, send_id)
            else:
                receipt = await adapter.client.send_group_note(
                    ctx.thread,
                    key,
                    title=title,
                    text=STARTER_ENTRY,
                    entry_format=entry_format,
                    extra=extra,
                )
        except SendError as error:
            status = "failed" if error.state in {"failed", "cancelled"} else "needs_review"
            store.finish_send(key, status, error.send_id)
            return _start_result(status)
        except NativeAPIError as error:
            if previous or error.code == "idempotency_conflict":
                store.finish_send(key, "needs_review", send_id)
                return _start_result("needs_review")
            store.finish_send(key, "failed")
            raise
        store.finish_send(key, "accepted", receipt["id"])
        store.mark_message(ctx.message_id, "replied")
        adapter.loop_guard.outgoing(ctx.thread, key, "", trigger=ctx.message_id)
        return _start_result("accepted", replayed=previous is not None)


def _is_group_note(raw):
    return raw.get("type") == 49 and raw.get("appMessageType") == 53


def _quote_target(ctx):
    quote = ctx.event.message_obj.raw_message.get("quote")
    if not isinstance(quote, dict) or quote.get("type") != 49:
        return None
    embedded = quote.get("embeddedSummary")
    if not (
        _is_group_note(quote) or isinstance(embedded, dict) and embedded.get("kind") == "group_note"
    ):
        return None
    server_id = quote.get("serverId")
    if (
        not isinstance(server_id, str)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", server_id)
        or quote.get("state") == "recalled"
        or ctx.adapter.state.is_recalled(ctx.thread, server_id)
    ):
        raise ToolError("not_available", "group_note_quote_unavailable")
    return quote


def _note_summary(ctx, raw):
    identity(raw, ctx)
    summary = raw.get("summary")
    entries = summary.get("entries") if isinstance(summary, dict) else None
    note_id = summary.get("noteId") if isinstance(summary, dict) else None
    message_id, server_id = raw.get("id"), raw.get("serverId")
    if (
        not _is_group_note(raw)
        or raw.get("recall") is not None
        or not isinstance(message_id, str)
        or not 1 <= len(message_id) <= 1024
        or not isinstance(server_id, str)
        or not 1 <= len(server_id) <= 20
        or ctx.adapter.state.is_recalled(ctx.thread, server_id)
        or not isinstance(entries, list)
        or len(entries) > MAX_NATIVE_ENTRIES
        or summary.get("kind") != "group_note"
        or not isinstance(note_id, str)
        or not 1 <= len(note_id) <= 256
    ):
        return None
    return summary


def _quoted_note_id(ctx, raw, quote):
    sender = quote.get("senderId")
    if raw.get("serverId") != quote["serverId"] or (sender and raw.get("senderId") != sender):
        raise ToolError("not_available", "group_note_quote_mismatch")
    summary = _note_summary(ctx, raw)
    if summary is None:
        raise ToolError("not_available", "group_note_quote_unavailable")
    return summary["noteId"]


async def _find_note(ctx, quote, title):
    client = ctx.adapter.client
    copies = {}
    cursor = ""
    seen_cursors = set()
    for _ in range(MAX_HISTORY_PAGES):
        page = await client.messages(ctx.thread, limit=HISTORY_PAGE_SIZE, cursor=cursor)
        items = page.get("items")
        if not isinstance(items, list) or len(items) > HISTORY_PAGE_SIZE:
            raise ToolError("not_available", "group_note_page_invalid")
        for raw in items:
            if not isinstance(raw, dict):
                raise ToolError("not_available", "group_note_item_invalid")
            if raw.get("deleted") is True:
                continue
            if _is_group_note(raw):
                summary = _note_summary(ctx, raw)
                if summary is not None:
                    copies.setdefault(summary["noteId"], (raw, summary))
            if quote and raw.get("serverId") == quote["serverId"]:
                return copies[_quoted_note_id(ctx, raw, quote)]
        cursor = page.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 8192 or cursor in seen_cursors:
            raise ToolError("not_available", "group_note_cursor_invalid")
        seen_cursors.add(cursor)
    if quote:
        original_id = ctx.adapter.state.find_message_id(ctx.thread, quote["serverId"])
        if original_id:
            original = await client.message(original_id)
            if original.get("id") == original_id:
                match = copies.get(_quoted_note_id(ctx, original, quote))
                if match is not None:
                    return match
    else:
        matches = []
        for raw, summary in copies.values():
            note_title = summary.get("title")
            if not title or isinstance(note_title, str) and note_title.strip().casefold() == title:
                matches.append((raw, summary))
        if len(matches) > 1:
            raise ToolError("ambiguous_target")
        if matches:
            return matches[0]
    raise ToolError("not_available", "group_note_not_found")


def _people_count(text):
    if not isinstance(text, str) or UNCERTAIN_PEOPLE.search(text):
        return None
    numbers = list(PEOPLE.finditer(text))
    if len(numbers) == 1:
        number = numbers[0]
        before = text[:number.start()].rstrip(" +＋")
        after = text[number.end():].strip(" 。！!")
        if after or before[-1:].isdigit():
            return None
    elif not numbers:
        number = PEOPLE_LABEL.search(text)
    else:
        return None
    if number is None:
        return None
    token = number[1]
    if token.isdecimal():
        return int(token)
    tens, separator, ones = token.partition("十")
    if separator and (not tens or tens in CHINESE_DIGITS) and (not ones or ones in CHINESE_DIGITS):
        return 10 * CHINESE_DIGITS.get(tens, 1) + CHINESE_DIGITS.get(ones, 0)
    return CHINESE_DIGITS.get(token)


async def _stats(ctx, title):
    title = _note_text(title, 200).casefold()
    quote = _quote_target(ctx)
    raw, summary = await _find_note(ctx, quote, title)
    await _check_request(ctx)
    store = ctx.adapter.state
    if store.is_recalled(ctx.thread, raw.get("serverId")) or (
        quote and store.is_recalled(ctx.thread, quote["serverId"])
    ):
        raise ToolError("not_available", "group_note_recalled")
    entries = summary["entries"]
    first = entries[0] if entries else None
    if (
        isinstance(first, dict)
        and summary.get("authorId") == first.get("senderId") == ctx.adapter.bot_self_id
        and first.get("text") == STARTER_ENTRY
    ):
        entries = entries[1:]
    counts = [
        _people_count(entry.get("text") if isinstance(entry, dict) else None) for entry in entries
    ]
    note_title = summary.get("title")
    return result(
        NOTE_STATS,
        "success",
        message="已统计群内 Native 本地保存的接龙记录。",
        title=note_title[:200] if isinstance(note_title, str) else None,
        entryCount=len(entries),
        confirmedPeople=sum(count for count in counts if count is not None),
        unspecifiedCount=counts.count(None),
        entryLimitReached=len(summary["entries"]) == MAX_NATIVE_ENTRIES,
        dataOnly=True,
    )


async def run_group_note(event, action, **params):
    try:
        ctx = group_note_context(event)
        if action == START_NOTE:
            return encode(await _start(ctx, **params))
        return encode(await _stats(ctx, **params))
    except ToolError as error:
        if error.status == "ambiguous_target":
            return encode(result(action, error.status, message="请引用要统计的那条接龙再 @ 我。"))
        if error.reason == "group_note_not_found":
            return encode(result(action, error.status, message="群近期记录里找不到这条接龙。"))
        if error.reason in {"group_note_quote_unavailable", "group_note_recalled"}:
            return encode(result(action, error.status, message="引用的接龙已撤回或当前无法读取。"))
        return encode(error_result(action, error))
    except Exception as error:
        return encode(error_result(action, error))
