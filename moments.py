"""WeChat Moments tools for administrators and authorized scheduled jobs."""

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from urllib.parse import urlsplit

from .event import link_card_text, link_card_url
from .native_client import NativeAPIError
from .tool_support import (
    ToolError,
    context,
    encode,
    is_native_event,
    result,
    scheduled_moment_context,
)

POST_MOMENT = "post_moment"
DELETE_MOMENT = "delete_moment"
# Keep the action name recorded in existing journals.
SCHEDULED_MOMENT_ACTION = "publish_moment"
PUBLISH_MOMENT_TOOL = "wechat_publish_moment"
DELETE_MOMENT_TOOL = "wechat_delete_moment"
MOMENT_TOOLS = {PUBLISH_MOMENT_TOOL, DELETE_MOMENT_TOOL}
POST_ACTIONS = {POST_MOMENT, SCHEDULED_MOMENT_ACTION}
MOMENT_ACTIONS = POST_ACTIONS | {DELETE_MOMENT}
NATIVE_CARD_VERSION = (4, 4, 0)
RESTART_REQUIRED = "当前机器人仍在使用旧版 Native 客户端，请重启 AstrBot 后再试。"
SOURCE_UNAVAILABLE = "引用内容不可用。请引用当前私聊中的文字或链接卡片。"
CARD_UNAVAILABLE = "引用卡片缺少有效的标题或链接，请重新分享卡片后再试。"


def _moment_id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", value) is not None
        and int(value) <= 2**64 - 1
    )


def _admin_context(event):
    if not is_native_event(event):
        raise ToolError("permission_denied")
    ctx = context(event, account_admin=True, send=True)
    if ctx.thread.endswith("@im.chatroom"):
        raise ToolError("permission_denied")
    return ctx


def available_moment_tools(event):
    if is_native_event(event):
        _admin_context(event)
        return MOMENT_TOOLS
    scheduled_moment_context(event)
    return {PUBLISH_MOMENT_TOOL}


async def _current_source(ctx, raw):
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
                "serverId",
                "senderId",
                "direction",
                "type",
                "appMessageType",
            )
        )
    ):
        raise ToolError("permission_denied")
    return current


async def _quoted_message(ctx, raw):
    reference = raw.get("quote")
    if not isinstance(reference, dict):
        raise ToolError("invalid_request", "moment_quote")
    server_id, sender = reference.get("serverId"), reference.get("senderId")
    app_type = reference.get("appMessageType")
    store, client = ctx.adapter.state, ctx.adapter.client

    def matches(item):
        return (
            isinstance(item, dict)
            and item.get("accountId") == ctx.account
            and item.get("threadId") == ctx.thread
            and item.get("serverId") == server_id
            and item.get("senderId") == sender
            and item.get("type") == reference.get("type")
            and (app_type is None or item.get("appMessageType") == app_type)
            and item.get("recall") is None
            and item.get("deleted") is not True
        )

    if (
        not _moment_id(server_id)
        or not isinstance(sender, str)
        or not sender
        or reference.get("state") == "recalled"
        or reference.get("type") not in (1, 49)
        or store.is_recalled(ctx.thread, server_id)
    ):
        raise ToolError("invalid_request", "moment_quote")
    message_id = store.find_message_id(ctx.thread, server_id)
    try:
        if message_id is None:
            page = await client.messages(ctx.thread, limit=50)
            items = page.get("items")
            if isinstance(items, list) and len(items) <= 50:
                candidates = [item.get("id") for item in items if matches(item)]
                if len(candidates) == 1:
                    message_id = candidates[0]
        if (
            not isinstance(message_id, str)
            or not message_id
            or len(message_id) > 8192
            or message_id == ctx.message_id
        ):
            raise ToolError("invalid_request", "moment_quote")
        original = await client.message(message_id)
        current = await _current_source(ctx, raw)
    except NativeAPIError:
        raise ToolError("invalid_request", "moment_quote") from None
    if (
        not matches(original)
        or original.get("id") != message_id
        or current.get("quote") != reference
        or store.is_recalled(ctx.thread, server_id)
        or ctx.event.get_extra("wechat_native_quote_invalidated")
    ):
        raise ToolError("invalid_request", "moment_quote")
    return original


def _post_state(job, account, operation_id=None):
    job_id, payload = job.get("id"), job.get("result")
    if (
        job.get("accountId") != account
        or job.get("kind") != "moment_post"
        or not isinstance(job_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", job_id)
        or (operation_id is not None and job_id != operation_id)
    ):
        return "needs_review", None, None
    state = job.get("state")
    if isinstance(payload, dict):
        outcome = payload.get("remoteOutcome")
        moment_id = payload.get("momentId")
        if outcome == "accepted" and _moment_id(moment_id):
            return "success", job_id, moment_id
        if state == "failed" and outcome in {"rejected", "not_attempted"}:
            return "failed", job_id, None
    if state in {"queued", "running"}:
        return "pending", job_id, None
    return "needs_review", job_id, None


async def _read_post(adapter, row):
    try:
        job = await adapter.client.moment_post_operation(row["operation_id"])
    except NativeAPIError:
        return row["status"], row["operation_id"], None
    return _post_state(job, row["account"], row["operation_id"])


async def recover_moment(adapter, row):
    if (
        row["action"] in POST_ACTIONS
        and row["operation_id"]
        and row["own_sender"] == adapter.bot_self_id
    ):
        result, operation_id, _ = await _read_post(adapter, row)
        adapter.state.finish_action(row["key"], result, operation_id)


async def _post_receipt(adapter, row, status, operation_id, moment_id):
    if status == "pending" and operation_id:
        try:
            async with asyncio.timeout(8):
                while status == "pending":
                    await asyncio.sleep(adapter.client.poll_interval)
                    status, _, moment_id = await _read_post(
                        adapter, dict(row, operation_id=operation_id, status=status)
                    )
        except TimeoutError:
            pass
    adapter.state.finish_action(row["key"], status, operation_id)
    return status, operation_id, moment_id


def _post_result(status, operation_id, moment_id):
    fields = {}
    if operation_id:
        fields["operationId"] = operation_id
    if moment_id:
        fields["momentId"] = moment_id
    return encode(result(PUBLISH_MOMENT_TOOL, status, **fields))


def _public_post(content):
    return {"content": content, "visibility": {"kind": "everyone"}}


def _card_field(value, limit):
    if not isinstance(value, str) or any(
        unicodedata.category(char) in ("Cc", "Cs") and char not in "\t\n\r" for char in value
    ):
        return ""
    value = value.strip()
    return value if len(value.encode("utf-8")) <= limit else ""


def _native_card_post(original, text):
    card = original.get("link")
    if not isinstance(card, dict):
        raise ToolError("invalid_request", "moment_card")
    title = _card_field(card.get("title"), 4096)
    url = _card_field(link_card_url(card.get("url")), 4096)
    if not title or not url.startswith(("http://", "https://")):
        raise ToolError("invalid_request", "moment_card")
    parsed = urlsplit(url)
    article = parsed.hostname == "mp.weixin.qq.com" and (
        parsed.path in ("/s", "/mp/appmsg/show") or parsed.path.startswith("/s/")
    )
    content = {"kind": "article" if article else "link", "title": title, "url": url, "text": text}
    if article and (account := _card_field(card.get("sourceName"), 256)):
        content["accountName"] = account
    return _public_post(content)


async def _chat_post_body(ctx, text, include_quote):
    raw = ctx.event.message_obj.raw_message
    if raw.get("type") == 49 and raw.get("appMessageType") == 57:
        original = await _quoted_message(ctx, raw)
        version = ctx.adapter.client.native_version
        if (
            include_quote
            and version is not None
            and version >= NATIVE_CARD_VERSION
            and original.get("type") == 49
            and original.get("appMessageType") in (4, 5)
        ):
            return _native_card_post(original, text)
        source_text = (
            original.get("body")
            if original.get("type") == 1
            else link_card_text(original).removeprefix("[链接卡片]")
        )
        if not isinstance(source_text, str) or not source_text.strip():
            raise ToolError("invalid_request", "moment_quote")
        if include_quote:
            source_text = source_text.strip()
            text = f"{text}\n\n{source_text}" if text else source_text
    else:
        if include_quote:
            raise ToolError("invalid_request", "moment_quote")
        await _current_source(ctx, raw)
    return _public_post({"kind": "text", "text": text})


def _digest(value):
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _can_post(client):
    return callable(getattr(client, "post_moment", None)) and callable(
        getattr(client, "moment_post_operation", None)
    )


async def _submit(ctx, action, body, *, key, server_id=None):
    adapter = ctx.adapter
    store, client = adapter.state, adapter.client
    if not store.claim_action(
        ctx.account,
        ctx.thread,
        ctx.message_id,
        action,
        key,
        _digest(body),
        "",
        server_id,
        adapter.bot_self_id,
        time.time(),
    ):
        return "needs_review", None, None
    operation_id = moment_id = None
    try:
        if action in POST_ACTIONS:
            job = await client.post_moment(body, key)
            status, operation_id, moment_id = _post_state(job, ctx.account)
        else:
            receipt = await client.delete_moment(body["id"])
            status = "success" if receipt.get("id") == body["id"] else "needs_review"
    except NativeAPIError as error:
        status = (
            "failed"
            if 400 <= error.status < 500 and error.status not in (408, 429)
            else "needs_review"
        )
    store.finish_action(key, status, operation_id)
    return status, operation_id, moment_id


async def _existing_receipt(adapter, row):
    if row["operation_id"]:
        return await _read_post(adapter, row)
    return row["status"], None, None


async def publish_moment(event, text, include_quote):
    if is_native_event(event):
        return await _run_chat_moment(event, POST_MOMENT, text, include_quote=include_quote)
    return await _publish_scheduled_moment(event, text, include_quote)


async def delete_moment(event, moment_id):
    return await _run_chat_moment(event, DELETE_MOMENT, moment_id)


async def _publish_scheduled_moment(event, text, include_quote):
    from .adapter import track_send_task

    try:
        ctx, job_id = scheduled_moment_context(event)
        adapter = ctx.adapter
        if include_quote is not False or not isinstance(text, str) or not text.strip():
            raise ToolError("invalid_request")
        body = _public_post({"kind": "text", "text": text.strip()})
        async with track_send_task(adapter), adapter.loop_guard.gate(ctx.thread):
            async with adapter._send_lock:
                client = adapter.client
                if not _can_post(client):
                    return encode(
                        result(PUBLISH_MOMENT_TOOL, "not_available", message=RESTART_REQUIRED)
                    )
                account = await client.account()
                status = await client.status()
                if scheduled_moment_context(event) != (ctx, job_id):
                    raise ToolError("permission_denied")
                if (
                    status.get("serverId") != adapter.state.server_id
                    or account.get("id") != ctx.account
                    or account.get("authenticated") is not True
                    or (account.get("ownUsername") or ctx.account) != adapter.bot_self_id
                ):
                    raise ToolError("not_available")
                if client.native_version is not None and client.native_version < (4, 3, 0):
                    return encode(
                        result(PUBLISH_MOMENT_TOOL, "not_available", reason="native_version")
                    )
                identity = [ctx.account, ctx.thread, adapter.bot_self_id, job_id, body]
                key = "astrbot-cron-moment-" + _digest(identity)
                store = adapter.state
                row = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
                if row is None:
                    previous_key = event.get_extra("wechat_native_scheduled_moment_key") or key
                    row = store.action_intent_by_key(previous_key)
                if row:
                    if (
                        row["action"] != SCHEDULED_MOMENT_ACTION
                        or row["own_sender"] != adapter.bot_self_id
                        or row["account"] != ctx.account
                        or row["thread"] != ctx.thread
                    ):
                        return encode(result(PUBLISH_MOMENT_TOOL, "needs_review"))
                    key = row["key"]
                    receipt = await _existing_receipt(adapter, row)
                else:
                    row = {"key": key, "account": ctx.account}
                    receipt = await _submit(ctx, SCHEDULED_MOMENT_ACTION, body, key=key)
                event.set_extra("wechat_native_scheduled_moment_key", key)
            status, operation_id, moment_id = await _post_receipt(adapter, row, *receipt)
        return _post_result(status, operation_id, moment_id)
    except ToolError as error:
        return encode(result(PUBLISH_MOMENT_TOOL, error.status))
    except NativeAPIError:
        return encode(result(PUBLISH_MOMENT_TOOL, "not_available"))


async def _run_chat_moment(event, action, argument, *, include_quote=False):
    from .adapter import track_send_task

    post = action == POST_MOMENT
    tool = PUBLISH_MOMENT_TOOL if post else DELETE_MOMENT_TOOL
    try:
        ctx = _admin_context(event)
        adapter = ctx.adapter
        client, store = adapter.client, adapter.state
        version = client.native_version
        if version is not None and version < (4, 3, 0):
            return encode(result(tool, "not_available", reason="native_version"))
        if post:
            if not isinstance(argument, str) or type(include_quote) is not bool:
                raise ToolError("invalid_request")
            argument = argument.strip()
            if not argument and not include_quote:
                raise ToolError("invalid_request")
        elif not _moment_id(argument):
            raise ToolError("invalid_request")
        async with track_send_task(adapter), adapter.loop_guard.gate(ctx.thread):
            async with adapter._send_lock:
                if _admin_context(event) != ctx:
                    raise ToolError("permission_denied")
                supported = (
                    _can_post(client) if post else callable(getattr(client, "delete_moment", None))
                )
                if not supported:
                    return encode(result(tool, "not_available", message=RESTART_REQUIRED))
                row = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
                raw = event.message_obj.raw_message
                if row:
                    if row["action"] != action or row["own_sender"] != adapter.bot_self_id:
                        return encode(result(tool, "needs_review"))
                    if not post and row["param_hash"] != _digest({"id": argument}):
                        return encode(result(tool, "needs_review"))
                    receipt = await _existing_receipt(adapter, row)
                else:
                    if post:
                        body = await _chat_post_body(ctx, argument, include_quote)
                    else:
                        await _current_source(ctx, raw)
                        body = {"id": argument}
                    if _admin_context(event) != ctx:
                        raise ToolError("permission_denied")
                    identity = [ctx.account, ctx.thread, ctx.message_id, action, _digest(body)]
                    key = "astrbot-moment-" + _digest(identity)
                    receipt = await _submit(
                        ctx, action, body, key=key, server_id=raw.get("serverId")
                    )
                    row = {"key": key, "account": ctx.account}
            if post:
                receipt = await _post_receipt(adapter, row, *receipt)
                return _post_result(*receipt)
            status = receipt[0]
            if status == "success":
                return encode(result(tool, status, momentId=argument))
            return encode(result(tool, status))
    except ToolError as error:
        if error.reason == "moment_quote":
            return encode(result(tool, error.status, message=SOURCE_UNAVAILABLE))
        if error.reason == "moment_card":
            return encode(result(tool, error.status, message=CARD_UNAVAILABLE))
        return encode(result(tool, error.status))
    except NativeAPIError:
        return encode(result(tool, "not_available"))
