"""Group-wide message pins, independent of personal chat ordering."""

import time

from .native_client import NativeAPIError
from .own_profile import digest
from .tool_support import ToolError, error_result, live_context, result, verify_source


def valid_pin(pin):
    return (
        isinstance(pin, dict)
        and type(pin.get("id")) is int
        and 0 <= pin["id"] < 2**32
        and isinstance(pin.get("serverId"), str)
        and pin["serverId"].isascii()
        and pin["serverId"].isdigit()
        and len(pin["serverId"]) <= 20
        and 0 < int(pin["serverId"]) < 2**64
        and isinstance(pin.get("summary"), str)
        and type(pin.get("messageType")) is int
        and "messageId" in pin
        and (
            pin["messageId"] is None or isinstance(pin["messageId"], str) and bool(pin["messageId"])
        )
    )


async def list_pins(client, room):
    items = (await client.group_pins(room)).get("items")
    if (
        not isinstance(items, list)
        or len(items) > 5
        or not all(map(valid_pin, items))
        or len({p["id"] for p in items}) != len(items)
    ):
        raise NativeAPIError(502)
    return items


def rejected(error):
    return error.code in ("group_pin_limit_reached", "group_pin_rejected") or (
        error.status in (400, 401, 403, 404, 422) and error.code != "group_pin_uncertain"
    )


def preview(pin):
    return pin["summary"][:256] if pin["messageId"] else "原消息不可用"


def same_pin(receipt, pin):
    return valid_pin(receipt) and all(receipt[k] == pin[k] for k in ("id", "serverId", "messageId"))


LIST = "wechat_list_group_pins"
SET = "wechat_set_group_pin"


def pin_context(event, write):
    ctx = live_context(event, group=True, write=write)
    adapter = ctx.adapter
    if (adapter.client.native_version or ()) < (4, 15, 0):
        raise ToolError("not_available")
    if write:
        if ctx.sender not in adapter.native_config.wechat_action_admins:
            raise ToolError("permission_denied")
        if not adapter.admin_client or adapter.admin_client.account_id != ctx.account:
            raise ToolError("configuration_error")
    return ctx


async def read(event):
    from .adapter import track_send_task

    try:
        ctx = pin_context(event, False)
        async with track_send_task(ctx.adapter):
            pins = await list_pins(ctx.adapter.client, ctx.thread)
        pin_context(event, False)
        visible = [p for p in pins if not ctx.adapter.state.is_recalled(ctx.thread, p["serverId"])]
        items = [
            dict(pin_id=p["id"], message_type=p["messageType"], summary=preview(p)) for p in visible
        ]
        event.set_extra(
            "wechat_native_pin_targets",
            {p["id"]: (p["serverId"], p["messageId"]) for p in visible},
        )
        return result(LIST, "success", items=items, count=len(items))
    except Exception as error:
        return error_result(LIST, error)


def matches(row, pins):
    if row["action"] == "pin_message":
        return any(
            p["messageId"] == row["target"] and p["serverId"] == row["server_id"] for p in pins
        )
    return not any(str(p["id"]) == row["target"] for p in pins)


async def review(adapter, row):
    if row["own_sender"] != adapter.bot_self_id:
        return result(SET, "needs_review")
    if row["status"] != "needs_review":
        return result(SET, row["status"], replayed=True)
    try:
        pins = await list_pins(adapter.client, row["thread"])
    except NativeAPIError:
        return result(SET, "needs_review")
    if matches(row, pins):
        adapter.state.finish_action(row["key"], "success")
        return result(SET, "success", message="已核实当前置顶状态。")
    return result(SET, "needs_review")


async def change(event, pinned, pin_id):
    from .adapter import track_send_task

    try:
        ctx = pin_context(event, True)
        if (
            type(pinned) is not bool
            or type(pin_id) is not int
            or (pin_id != -1 if pinned else not 0 <= pin_id < 2**32)
        ):
            raise ToolError("invalid_request")
        async with track_send_task(ctx.adapter), ctx.adapter.loop_guard.gate(ctx.thread):
            return await _change(ctx, pinned, pin_id)
    except Exception as error:
        return error_result(SET, error)


async def _change(ctx, pinned, pin_id):
    adapter = ctx.adapter
    reader, writer, store = adapter.client, adapter.admin_client, adapter.state
    identity = (ctx.account, ctx.thread, ctx.message_id)
    action = "pin_message" if pinned else "unpin_message"
    pin_context(ctx.event, True)
    existing = store.action_intent(*identity)
    if existing:
        if existing["action"] != action or (not pinned and existing["target"] != str(pin_id)):
            raise ToolError("invalid_request")
        return await review(adapter, existing)
    group = await reader.group(ctx.thread)
    admins = group.get("administratorIds")
    if (
        group.get("id") != ctx.thread
        or group.get("roomId") != ctx.thread
        or group.get("accountId", ctx.account) != ctx.account
        or group.get("deleted")
        or group.get("isInGroup") is not True
        or not adapter.bot_self_id
        or (
            group.get("ownerId") != adapter.bot_self_id
            and not (isinstance(admins, list) and adapter.bot_self_id in admins)
        )
    ):
        raise ToolError("permission_denied")
    await writer.open()
    pins = await list_pins(reader, ctx.thread)
    original = await verify_source(ctx)
    pin_context(ctx.event, True)
    if pinned:
        raw = ctx.event.message_obj.raw_message
        if not original or raw.get("type") != 49 or raw.get("appMessageType") != 57:
            raise ToolError("invalid_request")
        target, server = original["id"], original["serverId"]
        if any(p["messageId"] == target and p["serverId"] == server for p in pins):
            return result(SET, "success", message="该消息已经置顶。")
        if len(pins) >= 5:
            return result(SET, "not_available", message="群置顶已满五条，请先取消一条。")
    else:
        pin = next((p for p in pins if p["id"] == pin_id), None)
        selected = ctx.event.get_extra("wechat_native_pin_targets") or {}
        if (
            not pin
            or selected.get(pin_id) != (pin["serverId"], pin["messageId"])
            or store.is_recalled(ctx.thread, pin["serverId"])
        ):
            return result(SET, "invalid_request", message="请先查询当前群的置顶列表并核对目标。")
        target, server = str(pin_id), pin["serverId"]
    key = "group-pin-" + digest([*identity, action, target, server, adapter.bot_self_id])
    if not store.claim_action(
        *identity,
        action,
        key,
        digest([target, server]),
        target,
        server,
        adapter.bot_self_id,
        time.time(),
    ):
        return result(SET, "needs_review")
    try:
        if pinned:
            reply = await writer.pin_message(ctx.thread, target)
            confirmed = (
                valid_pin(reply) and reply["messageId"] == target and reply["serverId"] == server
            )
        else:
            confirmed = same_pin(await writer.unpin_message(ctx.thread, pin_id), pin)
    except NativeAPIError as error:
        if rejected(error):
            store.finish_action(key, "failed")
            return result(
                SET,
                "failed",
                message="群置顶已满五条，请先取消一条。"
                if error.code == "group_pin_limit_reached"
                else "置顶操作被拒绝。",
            )
        confirmed = False
    if not confirmed:
        return await review(adapter, store.action_intent(*identity))
    store.finish_action(key, "success")
    return result(SET, "success")
