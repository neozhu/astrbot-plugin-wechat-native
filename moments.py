"""Administrator commands and scheduled publication of WeChat Moments."""

import asyncio
import hashlib
import json
import re
import time

from .event import link_card_text
from .native_client import NativeAPIError
from .tool_support import ToolError, context, encode, result, scheduled_moment_context

POST_MOMENT = "post_moment"
DELETE_MOMENT = "delete_moment"
# Keep the action name recorded in existing journals.
SCHEDULED_MOMENT_ACTION = "publish_moment"
PUBLISH_MOMENT_TOOL = "wechat_publish_moment"
POST_ACTIONS = {POST_MOMENT, SCHEDULED_MOMENT_ACTION}
MOMENT_ACTIONS = POST_ACTIONS | {DELETE_MOMENT}
REVIEW = "朋友圈操作结果暂未确认，请勿重复提交。"
FAILED = "朋友圈操作失败。"
RESTART_REQUIRED = "当前机器人仍在使用旧版 Native 客户端，请重启 AstrBot 后再试。"
SOURCE_UNAVAILABLE = "引用内容不可用。请引用当前私聊中的文字或链接卡片。"
PUBLISH_USAGE = "用法：/发朋友圈 正文，或引用文字或链接卡片后发送 /发朋友圈。"


def _moment_id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", value) is not None
        and int(value) <= 2**64 - 1
    )


def _admin_context(event):
    ctx = context(event, account_admin=True, send=True)
    if ctx.thread.endswith("@im.chatroom"):
        raise ToolError("permission_denied")
    return ctx


async def _quoted_text(ctx, raw):
    reference = raw.get("quote")
    if not isinstance(reference, dict):
        raise ToolError("invalid_request", "moment_quote")
    server_id, sender = reference.get("serverId"), reference.get("senderId")
    store, client = ctx.adapter.state, ctx.adapter.client

    def matches(item):
        return (
            isinstance(item, dict)
            and item.get("accountId") == ctx.account
            and item.get("threadId") == ctx.thread
            and item.get("serverId") == server_id
            and item.get("senderId") == sender
            and item.get("type") == reference.get("type")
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
        current = await client.message(ctx.message_id)
    except NativeAPIError:
        raise ToolError("invalid_request", "moment_quote") from None
    text = (
        original.get("body")
        if original.get("type") == 1
        else link_card_text(original).removeprefix("[链接卡片]")
    )
    if (
        not matches(original)
        or original.get("id") != message_id
        or current.get("quote") != reference
        or current.get("recall") is not None
        or current.get("deleted") is True
        or any(
            current.get(key) != raw.get(key)
            for key in (
                "id",
                "accountId",
                "threadId",
                "serverId",
                "senderId",
                "type",
                "appMessageType",
            )
        )
        or store.is_recalled(ctx.thread, server_id)
        or not isinstance(text, str)
        or not text.strip()
    ):
        raise ToolError("invalid_request", "moment_quote")
    return text.strip()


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


def _post_reply(status, operation_id, moment_id):
    if status == "pending":
        return f"朋友圈发布处理中，Native 作业 ID：{operation_id}。请勿重复提交。"
    if status == "success":
        return f"朋友圈已发布，ID：{moment_id}。" if moment_id else "朋友圈已发布。"
    return FAILED if status == "failed" else REVIEW


def _public_post(text):
    return {"content": {"kind": "text", "text": text}, "visibility": {"kind": "everyone"}}


async def _post_body(ctx, argument):
    parts = argument.split(maxsplit=1)
    if parts and parts[0] == "仅自己":
        raise ToolError("invalid_request", "moment_private_visibility")
    if parts and parts[0] == "公开":
        argument = parts[1] if len(parts) > 1 else ""
    raw = ctx.event.message_obj.raw_message
    if raw.get("type") == 49 and raw.get("appMessageType") == 57:
        original = await _quoted_text(ctx, raw)
        argument = "\n\n".join(part for part in (argument, original) if part)
    if not argument:
        raise ToolError("invalid_request", "moment_post_usage")
    return _public_post(argument)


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


async def publish_scheduled_moment(event, text):
    from .adapter import track_send_task

    try:
        ctx, job_id = scheduled_moment_context(event)
        adapter = ctx.adapter
        if not isinstance(text, str) or not text.strip():
            raise ToolError("invalid_request")
        body = _public_post(text.strip())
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
        fields = {}
        if operation_id:
            fields["operationId"] = operation_id
        if moment_id:
            fields["momentId"] = moment_id
        return encode(result(PUBLISH_MOMENT_TOOL, status, **fields))
    except ToolError as error:
        return encode(result(PUBLISH_MOMENT_TOOL, error.status))
    except NativeAPIError:
        return encode(result(PUBLISH_MOMENT_TOOL, "not_available"))


async def run_moment_command(event, action):
    from .adapter import track_send_task

    try:
        ctx = _admin_context(event)
        adapter = ctx.adapter
        client, store = adapter.client, adapter.state
        version = client.native_version
        if version is not None and version < (4, 3, 0):
            return "朋友圈发布和删除需要 Native v4.3.0 或更高版本。"
        post = action == POST_MOMENT
        command = "发朋友圈" if post else "删朋友圈"
        parts = event.get_message_str().split(maxsplit=1)
        if not parts or parts[0].removeprefix("/") != command:
            raise ToolError("invalid_request")
        argument = parts[1].strip() if len(parts) > 1 else ""
        if not post and not _moment_id(argument):
            return "用法：/删朋友圈 <朋友圈 ID>。"
        async with track_send_task(adapter), adapter.loop_guard.gate(ctx.thread):
            async with adapter._send_lock:
                _admin_context(event)
                supported = (
                    _can_post(client) if post else callable(getattr(client, "delete_moment", None))
                )
                if not supported:
                    return RESTART_REQUIRED
                row = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
                if row:
                    if row["action"] != action or row["own_sender"] != adapter.bot_self_id:
                        return REVIEW
                    status, operation_id, moment_id = row["status"], row["operation_id"], None
                    if post and operation_id:
                        status, operation_id, moment_id = await _existing_receipt(adapter, row)
                else:
                    body = await _post_body(ctx, argument) if post else {"id": argument}
                    _admin_context(event)
                    identity = [ctx.account, ctx.thread, ctx.message_id, action, _digest(body)]
                    key = "astrbot-moment-" + _digest(identity)
                    status, operation_id, moment_id = await _submit(
                        ctx,
                        action,
                        body,
                        key=key,
                        server_id=event.message_obj.raw_message.get("serverId"),
                    )
                    row = {"key": key, "account": ctx.account}
            if post:
                receipt = await _post_receipt(adapter, row, status, operation_id, moment_id)
                return _post_reply(*receipt)
            if status == "success":
                return f"朋友圈已删除，ID：{argument}。"
            return FAILED if status == "failed" else REVIEW
    except ToolError as error:
        if error.reason == "loop_cooldown":
            return ""
        if error.reason == "moment_quote":
            return SOURCE_UNAVAILABLE
        if error.reason == "moment_post_usage":
            return PUBLISH_USAGE
        if error.reason == "moment_private_visibility":
            return "机器人发布的朋友圈统一公开。本次指定了「仅自己」，未提交。"
        if error.status == "permission_denied":
            return "仅当前微信账号的 AstrBot 管理员可在私聊中执行朋友圈命令。"
        return "当前无法执行朋友圈命令。"
