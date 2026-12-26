"""Private administrator tools for the current WeChat account."""

import re
import time

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image

from .native_client import MediaError, NativeAPIError, SendError
from .own_profile import FIELDS, MIN_VERSION, digest, matches, valid_patch
from .tool_support import (
    ToolError,
    context,
    encode,
    error_result,
    is_native_event,
    is_tool_error,
    result,
)

GET_PROFILE = "wechat_get_own_profile"
UPDATE_PROFILE = "wechat_update_own_profile"


def _context(event, action):
    if not is_native_event(event):
        raise ToolError("permission_denied")
    try:
        ctx = context(event, account_admin=True, send=True)
    except Exception as error:
        # A retained profile tool may call into a newer tool_support generation.
        if not is_tool_error(error):
            raise
        raise ToolError(error.status, error.reason) from None
    mode = getattr(ctx.adapter.native_config, "profile_management_mode", "disabled")
    version = ctx.adapter.client.native_version
    if ctx.thread.endswith("@im.chatroom") or mode not in ("read", "edit"):
        raise ToolError("permission_denied")
    if not callable(getattr(ctx.adapter.client, "own_profile", None)):
        raise ToolError("not_available")
    if version and version < MIN_VERSION:
        raise ToolError("not_available")
    if action == UPDATE_PROFILE:
        admin = ctx.adapter.admin_client
        if mode != "edit" or not admin or admin.account_id != ctx.account:
            raise ToolError("permission_denied")
    return ctx


def available_profile_tools(event):
    available = set()
    for action in (GET_PROFILE, UPDATE_PROFILE):
        try:
            _context(event, action)
        except ToolError:
            continue
        available.add(action)
    return available


async def _source(ctx, action):
    raw = ctx.event.message_obj.raw_message
    current = await ctx.adapter.client.message(ctx.message_id)
    if (
        current.get("recall") is not None
        or current.get("deleted")
        or _context(ctx.event, action) != ctx
        or any(
            current.get(k) != raw.get(k)
            for k in (
                "id",
                "threadId",
                "accountId",
                "serverId",
                "senderId",
                "direction",
                "body",
                "quote",
            )
        )
    ):
        raise ToolError("permission_denied")
    return current


def _claim(ctx, action, params, raw):
    key = "astrbot-profile-" + digest([ctx.account, ctx.thread, ctx.message_id])
    fingerprint = digest(params)
    store = ctx.adapter.state
    previous = store.recent_action(ctx.account, ctx.thread, action, target=fingerprint)
    if previous and previous["status"] == "needs_review":
        raise ToolError("needs_review")
    if not store.claim_action(
        ctx.account,
        ctx.thread,
        ctx.message_id,
        action,
        key,
        fingerprint,
        fingerprint,
        raw.get("serverId"),
        ctx.adapter.bot_self_id,
        time.time(),
    ):
        raise ToolError("needs_review")
    return key


async def get_profile(event, avatar, cover, refresh):
    from .adapter import track_send_task

    try:
        ctx = _context(event, GET_PROFILE)
        adapter = ctx.adapter
        if any(type(flag) is not bool for flag in (avatar, cover, refresh)):
            raise ToolError("invalid_request")
        async with track_send_task(adapter):
            profile = await adapter.client.own_profile(refresh=refresh)
            fields = {name: profile[name] for name in FIELDS | {"alias"} if name in profile}
            if not (avatar or cover):
                _context(event, GET_PROFILE)
                return encode(result(GET_PROFILE, "success", profile=fields))
            if not adapter.native_config.enable_media:
                raise ToolError("not_available")
            chain = MessageChain()
            for kind, include in (("avatar", avatar), ("cover", cover)):
                if include:
                    data = await adapter.client.profile_image(kind)
                    chain.chain.append(Image.fromBytes(data))
            async with adapter.loop_guard.gate(ctx.thread):
                raw = await _source(ctx, GET_PROFILE)
                key = _claim(ctx, GET_PROFILE, [avatar, cover], raw)
                try:
                    sent = await adapter._send_chain(ctx.thread, chain, source=raw, event=event)
                except (NativeAPIError, SendError, ValueError, RuntimeError):
                    raise ToolError("needs_review") from None
                if not sent or adapter.state.message_status(ctx.message_id) != "replied":
                    raise ToolError("needs_review")
                adapter.state.finish_action(key, "accepted")
                event.stop_event()
                return encode(
                    result(
                        GET_PROFILE,
                        "accepted",
                        profile=fields,
                        message="Native 已受理资料图片发送。",
                    )
                )
    except (ToolError, NativeAPIError, MediaError) as error:
        return encode(error_result(GET_PROFILE, error))


async def update_profile(event, nickname, signature, pat_suffix):
    from .adapter import track_send_task

    try:
        ctx = _context(event, UPDATE_PROFILE)
        adapter = ctx.adapter
        admin = adapter.admin_client
        values = {"nickname": nickname, "signature": signature, "patSuffix": pat_suffix}
        fields = {k: v for k, v in values.items() if v is not None}
        if not valid_patch(fields):
            raise ToolError("invalid_request")
        async with track_send_task(adapter), adapter.loop_guard.gate(ctx.thread):
            await admin.open()
            raw = await _source(ctx, UPDATE_PROFILE)
            body = raw.get("body") or ""
            names = {
                "nickname": "昵称|名字|改名",
                "signature": "签名",
                "patSuffix": "拍一拍|拍了拍",
            }
            if (
                not isinstance(body, str)
                or not re.search("改|设置|换|清空|清除|删除|更新|设为", body)
                or re.search("别|不要|不用|无需|禁止|暂不", body)
                or any(not re.search(names[k], body) for k in fields)
                or any(value and value not in body for value in fields.values())
                or ("" in fields.values() and not re.search("清空|清除|删除|空白", body))
            ):
                raise ToolError("permission_denied")
            store = adapter.state
            previous = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
            if previous:
                if previous["action"] != UPDATE_PROFILE or previous["param_hash"] != digest(fields):
                    raise ToolError("needs_review")
                return encode(result(UPDATE_PROFILE, previous["status"]))
            key = _claim(ctx, UPDATE_PROFILE, fields, raw)
            try:
                changed = await admin.update_profile(fields)
            except NativeAPIError as error:
                if error.status in (400, 401, 403, 404, 405, 413, 422):
                    store.finish_action(key, "failed")
                    raise
                try:
                    changed = await adapter.client.own_profile(refresh=True)
                except NativeAPIError:
                    raise ToolError("needs_review") from None
            if not matches(changed, fields):
                raise ToolError("needs_review")
            store.finish_action(key, "success")
            return encode(result(UPDATE_PROFILE, "success"))
    except (ToolError, NativeAPIError) as error:
        return encode(error_result(UPDATE_PROFILE, error))
