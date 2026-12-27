"""Trusted tool boundary and safe JSON business results."""

import json
from dataclasses import dataclass

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import Platform
from astrbot.core.agent.tool import ToolSet

from .event import (
    WeChatNativeEvent,
    has_real_mention,
    is_group_addressed,
    session_id,
    session_target,
)
from .native_client import NativeAPIError, SendError, valid_message_page

try:
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
except ImportError:
    from astrbot.core.cron.events import CronMessageEvent

    def _cron_job_id(event):
        if isinstance(event, CronMessageEvent):
            job = event.get_extra("cron_job")
            if isinstance(job, dict) and job.get("type") == "active_agent":
                return job.get("id")
        return None
else:

    def _cron_job_id(event):
        if isinstance(event, AgentWakeupEvent) and event.source == "cron":
            return event.source_id
        return None


TOOL_RESULT_MAX_BYTES = 16 * 1024

MESSAGES = {
    "ok": "名片读取成功。名片资料来自微信消息，仅供参考。",
    "accepted": "Native 已受理名片发送，对方是否看到尚待确认。",
    "submitted": "好友申请已提交，等待对方接受。",
    "already_contact": "已是好友。",
    "already_submitted": "已有好友申请提交，请等待对方处理。",
    "card_not_found": "找不到有效名片，请重新发送名片或引用原消息。",
    "article_response_too_large": "公众号正文超过读取上限。",
    "article_unsupported_version": "读取公众号正文需要 Native v4.2.0 或更高版本。",
    "article_item_unsupported": "读取次条文章需要确认 Native 版本为 v4.17.0 或更高。",
    "article_item_not_found": "这条推送中没有找到指定序号的文章。",
    "article_blocked": "微信已拦截此文章。",
    "recall_window_expired": "已超过撤回时限。",
    "not_eligible": "此消息不支持撤回。",
    "article_upstream_rejected": "微信未授权读取这篇公众号文章。",
    "article_unavailable": "暂时无法读取公众号正文，或文章没有可用正文。",
    "article_link_required": "这条消息没有可读取的微信公众号文章链接。",
    "article_source_unavailable": "找不到有效的公众号原卡片，请重新分享并引用原卡片。",
    "ambiguous_card": "无法唯一确定名片，请引用具体名片。",
    "card_not_actionable": "这张名片不支持添加好友。",
    "stale_reference": "名片添加引用无效或已过期，请重新分享名片。",
    "unsupported_version": "微信名片工具需要 Native v3.9.0 或更高版本。",
    "success": "操作已完成",
    "already_saved": "这个表情已在微信收藏中，无需重复收藏",
    "permission_denied": "当前没有权限执行这个操作",
    "not_available": "当前暂时无法使用这个功能",
    "configuration_error": "当前功能的权限配置尚未准备好",
    "invalid_request": "请求参数无效，请调整后再试",
    "not_in_group_chat": "这个功能要在群里使用",
    "invalid_cursor": "分页信息已失效，请重新查询",
    "ambiguous_target": "请明确要撤回哪一条消息",
    "already_recalled": "这条消息已经撤回",
    "not_recallable": "这条消息目前无法撤回",
    "rate_limited": "操作太频繁，请稍后再试",
    "pending": "操作已受理，仍在处理中",
    "partial": "修改仅部分生效，请先同步资料核对",
    "needs_review": "操作结果暂时无法确认，请勿重复提交",
    "failed": "操作未能完成",
}

STICKER_ERROR_MESSAGES = {
    "sticker_selection_expired": (
        "表情候选来自之前的消息或已过期，尚未提交发送。"
        "请在当前请求中重新查找候选，再发送新的 selection_id。"
    ),
    "sticker_saved_original_unavailable": "选中收藏表情本地尚无可用的 GIF 缓存，尚未提交表情发送。",
    "sticker_pack_original_unavailable": "选中表情尚无可验证的原始 GIF，尚未提交表情发送。",
}


class ToolError(Exception):
    def __init__(self, status, reason="business_state"):
        self.status = status
        self.reason = reason


def hide_tools(req, items):
    """Remove only these tool objects without mutating AstrBot's shared tools."""
    removed = {id(tool) for tool in items}
    tools = [tool for tool in req.func_tool.tools if id(tool) not in removed]
    req.func_tool = ToolSet(tools) if tools else None


def result(action, status, **fields):
    return {
        "ok": status
        in {
            "success",
            "already_saved",
            "ok",
            "accepted",
            "submitted",
            "already_contact",
            "already_submitted",
        },
        "status": status,
        "action": action,
        "message": MESSAGES[status],
        "retryable": False,
        **fields,
    }


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _trim_text(value, field):
    original = value[field]
    value[field] = ""
    value["truncated"] = True
    budget = TOOL_RESULT_MAX_BYTES - len(_encode(value).encode("utf-8"))
    # JSON adds escape characters for quotes, backslashes, and line breaks.
    low, high = 0, min(len(original), max(0, budget))
    while low < high:
        midpoint = (low + high + 1) // 2
        if len(_encode(original[:midpoint]).encode("utf-8")) - 2 <= budget:
            low = midpoint
        else:
            high = midpoint - 1
    value[field] = original[:low]


def encode(value, *, truncate_text=None):
    while True:
        text = _encode(value)
        if len(text.encode("utf-8")) <= TOOL_RESULT_MAX_BYTES:
            return text
        if truncate_text and value.get(truncate_text):
            _trim_text(value, truncate_text)
        elif value.get("items"):
            value["items"].pop()
            value["count"] = len(value["items"])
            value["truncated"] = True
        else:
            return json.dumps(result(value["action"], "not_available"), ensure_ascii=False)


def is_tool_error(error):
    if isinstance(error, ToolError):
        return True
    error_type = type(error)
    initializer = error_type.__init__
    namespace = getattr(initializer, "__globals__", None)
    # AstrBot may replace the module object while an existing adapter retains
    # the old class. A matching name alone is not a trusted business exception.
    same_source_generation = (
        isinstance(namespace, dict)
        and namespace.get("__name__") == ToolError.__module__
        and namespace.get("ToolError") is error_type
        and getattr(getattr(initializer, "__code__", None), "co_filename", None)
        == ToolError.__init__.__code__.co_filename
    )
    return (
        error_type.__module__ == ToolError.__module__
        and error_type.__qualname__ == ToolError.__qualname__
        and (namespace is globals() or same_source_generation)
        and getattr(error, "status", None) in MESSAGES
    )


def error_result(action, error):
    reason = None
    if is_tool_error(error):
        status = error.status
        reason = error.reason
        logger.warning(
            "WeChat Native 工具拒绝：action=%s status=%s reason=%s", action, status, error.reason
        )
    elif isinstance(error, NativeAPIError):
        logger.warning(
            "WeChat Native 工具请求失败：action=%s http=%s code=%s",
            action,
            error.status,
            error.code,
        )
        status = (
            "invalid_cursor"
            if error.code == "invalid_cursor"
            else "configuration_error"
            if error.status == 401 or error.code in {"insufficient_scope", "forbidden"}
            else "permission_denied"
            if error.status == 403
            else "rate_limited"
            if error.status == 429
            else "not_available"
        )
    else:
        # No exception repr/trace: upstream errors can embed secrets or chat text.
        logger.warning("WeChat Native 工具失败：action=%s type=%s", action, type(error).__name__)
        status = "failed"
    if action in {"save", "send"} and reason in STICKER_ERROR_MESSAGES:
        output = result(action, status, reason=reason, message=STICKER_ERROR_MESSAGES[reason])
        if reason == "sticker_selection_expired":
            output["next_action"] = "wechat_find_stickers"
        return output
    return result(action, status)


@dataclass(frozen=True)
class ToolContext:
    event: object
    adapter: object
    account: str
    thread: str
    sender: str
    message_id: str


def _is_owned_reloaded_native_event(event, adapter, adapter_type):
    """Allow class identity drift only for a trusted event from an adapter generation."""
    if not isinstance(event, AstrMessageEvent) or not isinstance(adapter, Platform):
        return False

    event_type, actual_adapter_type = type(event), type(adapter)
    if (event_type.__module__, event_type.__qualname__) != (
        WeChatNativeEvent.__module__,
        WeChatNativeEvent.__qualname__,
    ) or (actual_adapter_type.__module__, actual_adapter_type.__qualname__) != (
        adapter_type.__module__,
        adapter_type.__qualname__,
    ):
        return False

    # Resolve the classes held by the adapter's own module generation.
    # A matching name alone must never authorize a tool invocation.
    factory = getattr(actual_adapter_type, "create_event", None)
    namespace = getattr(factory, "__globals__", None)
    if not isinstance(namespace, dict) or (
        namespace.get("WeChatNativeEvent") is not event_type
        or namespace.get("WeChatNativeAdapter") is not actual_adapter_type
    ):
        return False

    message_id = getattr(getattr(event, "message_obj", None), "message_id", None)
    retained = getattr(adapter, "_events", None)
    return (
        isinstance(message_id, str)
        and bool(message_id)
        and retained is not None
        and retained.get(message_id) is event
    )


def is_native_event(event):
    from .adapter import WeChatNativeAdapter

    adapter = getattr(event, "adapter", None)
    return (
        isinstance(event, WeChatNativeEvent) and isinstance(adapter, WeChatNativeAdapter)
    ) or _is_owned_reloaded_native_event(event, adapter, WeChatNativeAdapter)


def scheduled_moment_context(event):
    from .adapter import WeChatNativeAdapter

    job_id = _cron_job_id(event)
    if not isinstance(job_id, str) or not job_id or not event.is_admin():
        raise ToolError("permission_denied")
    if not event.is_private_chat() or event.session.platform_id != event.get_platform_id():
        raise ToolError("permission_denied")
    adapter = event.context_obj.get_platform_inst(event.session.platform_id)
    if not isinstance(adapter, WeChatNativeAdapter):
        raise ToolError("permission_denied")
    cfg = adapter.native_config
    if job_id not in cfg.moments_cron_job_ids or adapter.client.account_id != cfg.account_id:
        raise ToolError("permission_denied")
    try:
        thread = session_target(event.session.session_id, cfg.account_id)
    except (ValueError, TypeError, AttributeError):
        raise ToolError("permission_denied") from None
    if (
        event.session.session_id != session_id(cfg.account_id, thread)
        or thread.endswith(("@chatroom", "@im.chatroom", "@weclaw"))
        or not cfg.enable_private_reply
        or (cfg.allowed_users and thread not in cfg.allowed_users)
    ):
        raise ToolError("permission_denied")
    if (
        adapter.stopped
        or adapter._state_closed
        or adapter.client.closed
        or event.is_stopped()
        or not adapter.state.server_id
    ):
        raise ToolError("not_available")
    if adapter.loop_guard.blocked(thread):
        raise ToolError("not_available", "loop_cooldown")
    run_id = event.message_obj.message_id
    if not isinstance(run_id, str) or not run_id:
        raise ToolError("permission_denied")
    ctx = ToolContext(
        event, adapter, cfg.account_id, thread, event.get_sender_id(), f"cron:{run_id}"
    )
    return ctx, job_id


def context(
    event,
    *,
    write=False,
    group=False,
    send=False,
    stickers=False,
    sticker_recovery=False,
    friends=False,
    account_admin=False,
    require_real_mention=False,
):
    adapter = getattr(event, "adapter", None)
    if not is_native_event(event):
        if not isinstance(event, WeChatNativeEvent):
            logger.warning(
                "WeChat Native 工具事件类型：actual=%s.%s expected=%s.%s",
                type(event).__module__,
                type(event).__qualname__,
                WeChatNativeEvent.__module__,
                WeChatNativeEvent.__qualname__,
            )
            raise ToolError("not_available", "event_type_mismatch")
        raise ToolError("not_available", "adapter_type_mismatch")
    raw = event.message_obj.raw_message
    cfg = adapter.native_config
    if stickers and (
        not cfg.enable_stickers or adapter._events.get(event.message_obj.message_id) is not event
    ):
        raise ToolError("not_available", "stickers_disabled_or_unowned_event")
    enabled = cfg.enable_wechat_actions if write else cfg.enable_history_tools
    if adapter.stopped or adapter._state_closed:
        raise ToolError("not_available", "adapter_stopped")
    if adapter.client.closed:
        raise ToolError("not_available", "native_client_closed")
    if friends and not cfg.enable_friend_requests:
        raise ToolError("not_available", "friend_requests_disabled")
    if friends or account_admin:
        if (
            adapter._events.get(event.message_obj.message_id) is not event
            or adapter.client.account_id != cfg.account_id
            or event.is_admin() is not True
            or event.is_private_chat() is not True
        ):
            raise ToolError("permission_denied")
    if not send and not stickers and not friends and not enabled:
        raise ToolError(
            "not_available", "wechat_actions_disabled" if write else "history_tools_disabled"
        )
    if not isinstance(raw, dict) or any(
        not isinstance(raw.get(k), str) or not raw[k]
        for k in ("id", "accountId", "threadId", "senderId")
    ):
        raise ToolError("invalid_request")
    thread, sender = raw["threadId"], raw["senderId"]
    expected_session = session_id(cfg.account_id, thread, sender if cfg.unique_session else None)
    try:
        valid = (
            raw["accountId"] == cfg.account_id
            and raw["id"] == event.message_obj.message_id
            and raw.get("direction") == "incoming"
            and sender == event.get_sender_id()
            and not thread.endswith("@weclaw")
            and not sender.endswith("@weclaw")
            and sender != adapter.bot_self_id
            and event.message_obj.self_id == adapter.bot_self_id
            and event.session.platform_id == adapter.meta().id
            and event.session.session_id == expected_session
            and session_target(event.session.session_id, cfg.account_id) == thread
            and (
                adapter.state.message_status(raw["id"]) in {"queued", "replied"}
                or (
                    stickers
                    and sticker_recovery
                    and adapter.state.message_status(raw["id"])
                    in {"needs_review", "partial", "failed"}
                    and adapter.state.sticker_operation(cfg.account_id, thread, raw["id"], "send")
                    is not None
                )
            )
            and adapter.state.message_matches(raw["id"], thread, raw.get("serverId"))
        )
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid or raw.get("recall") is not None or event.is_stopped():
        raise ToolError("permission_denied")
    if adapter.loop_guard.blocked(thread):
        raise ToolError("not_available", "loop_cooldown")
    is_group = thread.endswith("@chatroom")
    if (friends or account_admin) and (is_group or thread.endswith("@im.chatroom")):
        raise ToolError("permission_denied")
    if group and not is_group:
        raise ToolError("not_in_group_chat")
    if is_group:
        if cfg.group_reply_mode == "disabled" or (
            cfg.allowed_groups and thread not in cfg.allowed_groups
        ):
            raise ToolError("permission_denied")
        if cfg.group_reply_mode == "mention" and not (
            has_real_mention(raw)
            if require_real_mention
            else is_group_addressed(raw, adapter.bot_self_id)
        ):
            raise ToolError("permission_denied")
    elif not cfg.enable_private_reply or (cfg.allowed_users and sender not in cfg.allowed_users):
        raise ToolError("permission_denied")
    return ToolContext(event, adapter, cfg.account_id, thread, sender, raw["id"])


async def submit_or_recover_send(ctx, key, previous, *, submit, is_conflict):
    """Caller holds the loop gate and send lock and has validated any new submission."""
    adapter = ctx.adapter
    store = adapter.state
    if previous is None:
        store.begin_send(key, ctx.message_id, ctx.thread)
    send_id = previous["send_id"] if previous else None
    try:
        if previous is None:
            receipt = await submit()
        else:
            receipt = await adapter.client.send_intent_receipt(ctx.thread, key, send_id)
    except SendError as error:
        status = "failed" if error.state in {"failed", "cancelled"} else "needs_review"
        store.finish_send(key, status, error.send_id)
        return status
    except NativeAPIError as error:
        if previous or is_conflict(error):
            store.finish_send(key, "needs_review", send_id)
            return "needs_review"
        store.finish_send(key, "failed", None)
        raise
    store.finish_send(key, "accepted", receipt["id"])
    store.mark_message(ctx.message_id, "replied")
    adapter.loop_guard.outgoing(ctx.thread, key, "", trigger=ctx.message_id)
    return "accepted"


async def find_quoted_message(ctx, reference, *, limit, accept=None, max_id_length=None):
    """Resolve a validated quote in this chat and recheck the original after lookup."""
    server_id, sender, kind = reference["serverId"], reference["senderId"], reference["type"]
    app_type = reference.get("appMessageType")
    client = ctx.adapter.client

    def matches(item):
        return (
            isinstance(item, dict)
            and item.get("accountId") == ctx.account
            and item.get("threadId") == ctx.thread
            and item.get("serverId") == server_id
            and item.get("senderId") == sender
            and item.get("type") == kind
            and (app_type is None or item.get("appMessageType") == app_type)
            and item.get("recall") is None
            and item.get("deleted") is not True
            and (accept is None or accept(item))
        )

    message_id = ctx.adapter.state.find_message_id(ctx.thread, server_id)
    if message_id is None:
        items = (await client.messages(ctx.thread, limit=limit)).get("items")
        if not valid_message_page(items, limit):
            return None
        candidates = [item.get("id") for item in items if matches(item)]
        if len(candidates) != 1:
            return None
        message_id = candidates[0]
    if (
        not isinstance(message_id, str)
        or not message_id
        or message_id == ctx.message_id
        or (max_id_length is not None and len(message_id) > max_id_length)
    ):
        return None
    original = await client.message(message_id)
    if not matches(original) or original.get("id") != message_id:
        return None
    return original


def identity(item, ctx):
    if (
        not isinstance(item, dict)
        or item.get("accountId") != ctx.account
        or item.get("threadId") != ctx.thread
    ):
        raise ToolError("not_available", "message_scope_mismatch")


def page_args(limit, cursor):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ToolError("invalid_request")
    if not isinstance(cursor, str) or len(cursor) > 8192:
        raise ToolError("invalid_cursor")


def live_context(event, **options):
    ctx = context(event, require_real_mention=True, **options)
    adapter = ctx.adapter
    if adapter._events.get(ctx.message_id) is not event or adapter.client.account_id != ctx.account:
        raise ToolError("permission_denied")
    return ctx


async def verify_source(ctx):
    """Verify a live tool trigger and its quoted target immediately before a mutation."""
    raw = ctx.event.message_obj.raw_message
    quote = raw.get("quote")
    original = None
    original_id = ctx.event.get_extra("wechat_native_quote_original_id")
    if original_id and ctx.event.get_extra("wechat_native_recent_image"):
        await ctx.adapter._check_quote_original(raw, ctx.event, original_id)
    if quote is not None:
        if (
            not isinstance(quote, dict)
            or quote.get("state") == "recalled"
            or not all(isinstance(quote.get(k), str) and quote[k] for k in ("senderId", "serverId"))
            or type(quote.get("type")) is not int
        ):
            raise ToolError("permission_denied")
        original = await find_quoted_message(ctx, quote, limit=20)
        if not original or (original_id and original.get("id") != original_id):
            raise ToolError("not_available")
    latest = await ctx.adapter.client.message(ctx.message_id)
    if (
        any(
            latest.get(k) != raw.get(k)
            for k in (
                "id",
                "accountId",
                "threadId",
                "serverId",
                "senderId",
                "type",
                "appMessageType",
                "direction",
            )
        )
        or latest.get("recall") is not None
        or latest.get("deleted")
    ):
        raise ToolError("permission_denied")
    current = latest.get("quote")
    if quote is None and current is None:
        return None
    if (
        quote is None
        or not isinstance(current, dict)
        or current.get("state") == "recalled"
        or any(current.get(k) != quote.get(k) for k in ("senderId", "serverId", "type"))
    ):
        raise ToolError("permission_denied")
    if ctx.adapter._state_closed or ctx.adapter.state.is_recalled(ctx.thread, quote["serverId"]):
        raise ToolError("not_available")
    return original
