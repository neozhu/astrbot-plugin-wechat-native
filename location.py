"""Static locations. Native owns coordinate conversions."""

import math
import secrets
import unicodedata

from astrbot.api.message_components import Location

from .connection_probe import identity_hash
from .event import has_real_mention
from .login_session import LoginError
from .native_client import NativeAPIError
from .own_profile import digest
from .tool_support import (
    ToolError,
    error_result,
    live_context,
    result,
    submit_or_recover_send,
    verify_source,
)


def available(adapter):
    return adapter.native_config.enable_location and (adapter.client.native_version or ()) >= (
        4,
        15,
        0,
    )


def line(value):
    return (
        isinstance(value, str)
        and len(value.encode("utf-8", "surrogatepass")) <= 4096
        and all(unicodedata.category(c) not in {"Cc", "Cs", "Zl", "Zp"} for c in value)
    )


def valid_coordinates(lat, lon):
    return all(
        type(v) in (int, float) and -limit <= v <= limit and math.isfinite(v)
        for v, limit in ((lat, 90), (lon, 180))
    )


def card(name, lat, lon, address="", system="wgs84"):
    if (
        not valid_coordinates(lat, lon)
        or system not in ("wgs84", "gcj02")
        or not line(name)
        or not name.strip()
        or not line(address)
    ):
        raise ValueError("微信位置参数无效")
    data = {"name": name.strip(), "latitude": lat, "longitude": lon, "coordinateSystem": system}
    if address.strip():
        data["address"] = address.strip()
    return data


def incoming(raw):
    data = raw.get("location")
    if not isinstance(data, dict) or data.get("coordinateSystem") != "wgs84":
        return None
    lat, lon = data.get("latitude"), data.get("longitude")
    name, address = data.get("name"), data.get("address")
    if not valid_coordinates(lat, lon) or any(
        x is not None and not line(x) for x in (name, address)
    ):
        return None
    return Location(lat=lat, lon=lon, title=name or "", content=address or "")


def describe(loc):
    return f"[微信位置] {loc.title or '位置'} {loc.content} (WGS-84 {loc.lat}, {loc.lon})"


SEND_LOCATION = "wechat_send_location"
LIST_SAVED = "wechat_list_saved_locations"
SEND_SAVED = "wechat_send_saved_location"


def saved_key(bot_id, identity, server, username):
    return "saved_locations:" + digest([bot_id, identity, server, username])


async def manage_saved(kv, key, args, enabled):
    items = await kv.get_kv_data(key, [])
    revision = digest([key, items])
    if args["action"] in ("read", "sync"):
        return dict(items=items, revision=revision, enabled=enabled)
    if args["revision"] != revision:
        raise LoginError("账号或位置列表已变化，请刷新后重试。", 409)
    items = list(items)
    if args["action"] == "delete_location":
        remaining = [p for p in items if p["id"] != args["id"]]
        if len(remaining) == len(items):
            raise LoginError("位置已变化，请刷新后重试。", 409)
        items = remaining
    else:
        item = args["item"]
        fields = {
            "id",
            "name",
            "address",
            "latitude",
            "longitude",
            "coordinateSystem",
            "tags",
            "default",
            "enabled",
        }
        if (
            not isinstance(item, dict)
            or item.keys() != fields
            or not isinstance(item["id"], str)
            or type(item["default"]) is not bool
            or type(item["enabled"]) is not bool
            or not isinstance(item["tags"], list)
            or len(item["tags"]) > 12
            or not all(line(tag) and 0 < len(tag.strip()) <= 32 for tag in item["tags"])
        ):
            raise LoginError("位置参数无效，最多 12 个标签，每个不超过 32 字。", 400)
        try:
            data = card(
                item["name"],
                item["latitude"],
                item["longitude"],
                item["address"],
                item["coordinateSystem"],
            )
        except ValueError:
            raise LoginError("请检查位置名称、地址、坐标及坐标系。", 400) from None
        index = len(items)
        if item["id"]:
            index = next((i for i, p in enumerate(items) if p["id"] == item["id"]), -1)
            if index < 0:
                raise LoginError("位置已变化，请刷新后重试。", 409)
        elif len(items) >= 50:
            raise LoginError("每个账号最多保存 50 个位置。", 400)
        if item["default"]:
            items = [dict(p, default=False) for p in items]
        # Rotate the selection ID on edit so an old model selection cannot send new coordinates.
        items[index : index + 1] = [
            dict(
                data,
                id=secrets.token_hex(12),
                address=data.get("address", ""),
                tags=list(dict.fromkeys(t.strip() for t in item["tags"])),
                default=item["default"],
                enabled=item["enabled"],
            )
        ]
    await kv.put_kv_data(key, items)
    return {"ok": True}


async def quoted_location(adapter, raw):
    quote = raw["quote"]
    thread = raw["threadId"]
    if quote.get("state") == "recalled" or not all(
        isinstance(quote.get(k), str) and quote[k] for k in ("senderId", "serverId")
    ):
        return None
    mid = adapter.state.find_message_id(thread, quote["serverId"])
    if not mid or mid == raw["id"]:
        return None
    try:
        original = await adapter.client.message(mid)
    except NativeAPIError:
        return None
    if (
        original.get("id") != mid
        or original.get("accountId") != raw["accountId"]
        or original.get("threadId") != thread
        or original.get("deleted")
        or original.get("recall") is not None
        or adapter._state_closed
        or adapter.state.is_recalled(thread, quote["serverId"])
        or any(original.get(k) != quote[k] for k in ("type", "serverId", "senderId"))
    ):
        return None
    loc = incoming(original)
    return (mid, describe(loc)) if loc else None


def tool_context(event):
    ctx = live_context(event, send=True)
    if not available(ctx.adapter):
        raise ToolError("not_available")
    if ctx.thread.endswith("@im.chatroom") or (
        ctx.thread.endswith("@chatroom")
        and ctx.adapter.native_config.group_reply_mode == "probability"
        and not event.is_wake
        and not has_real_mention(event.message_obj.raw_message)
    ):
        raise ToolError("permission_denied")
    return ctx


def same_source(source, latest):
    return not latest.get("deleted") and all(
        latest.get(key) == source.get(key)
        for key in ("senderId", "direction", "type", "appMessageType", "quote")
    )


def check_reply(adapter, event, thread):
    try:
        ctx = tool_context(event) if event is not None else None
    except ToolError:
        ctx = None
    if not ctx or ctx.adapter is not adapter or ctx.thread != thread:
        raise ValueError("位置发送需要当前会话的有效触发消息")
    return ctx


async def check_quote(ctx):
    try:
        await verify_source(ctx)
    except (ToolError, NativeAPIError):
        ctx.event.set_extra("wechat_native_quote_invalidated", True)
        ctx.event.stop_event()
        raise ValueError("位置引用来源已失效，未提交发送") from None


async def enabled_places(kv, ctx):
    adapter = ctx.adapter
    server = adapter.state.server_id
    if not server or not adapter.bot_self_id:
        raise ToolError("not_available")
    key = saved_key(
        adapter.meta().id, identity_hash(adapter.native_config), server, adapter.bot_self_id
    )
    places = await kv.get_kv_data(key, [])
    tool_context(ctx.event)
    return [item for item in places if item.get("enabled") is True]


async def list_saved(kv, event):
    from .adapter import track_send_task

    try:
        ctx = tool_context(event)
        async with track_send_task(ctx.adapter):
            places = await enabled_places(kv, ctx)
            items = [{k: p[k] for k in ("id", "name", "tags", "default")} for p in places]
            return result(LIST_SAVED, "success", items=items, count=len(items))
    except Exception as error:
        return error_result(LIST_SAVED, error)


async def send(
    event,
    name="",
    latitude=None,
    longitude=None,
    address="",
    coordinate_system="wgs84",
    *,
    kv=None,
    location_id=None,
):
    from .adapter import track_send_task

    action = SEND_LOCATION if kv is None else SEND_SAVED
    try:
        ctx = tool_context(event)
        adapter = ctx.adapter
        key = "astrbot-location-" + digest(
            [ctx.account, adapter.meta().id, adapter.bot_self_id, ctx.thread, ctx.message_id]
        )
        async with (
            track_send_task(adapter),
            adapter.loop_guard.gate(ctx.thread),
            adapter._send_lock,
        ):
            tool_context(event)
            previous = adapter.state.send_record(key)
            if not previous:
                await verify_source(ctx)
                tool_context(event)
            if kv is not None:
                places = await enabled_places(kv, ctx)
                item = next((p for p in places if p["id"] == location_id), None)
                if item is None:
                    raise ToolError("not_available")
                name, address = item["name"], item["address"]
                latitude, longitude = item["latitude"], item["longitude"]
                coordinate_system = item["coordinateSystem"]
            try:
                payload = card(name, latitude, longitude, address, coordinate_system)
            except ValueError:
                raise ToolError("invalid_request") from None
            signature = digest(payload)
            if previous and event.get_extra("wechat_native_location_digest") != signature:
                raise ToolError("invalid_request")
            if not previous:
                event.set_extra("wechat_native_location_digest", signature)
            if previous and previous["state"] in {"accepted", "failed"}:
                status = previous["state"]
            else:
                status = await submit_or_recover_send(
                    ctx,
                    key,
                    previous,
                    submit=lambda: adapter.client.send_location(ctx.thread, payload, key),
                    is_conflict=lambda err: err.status in (408, 409, 429) or err.status >= 500,
                )
            return result(
                action,
                status,
                **({"replayed": True} if previous else {}),
                **({"message": "位置发送请求已受理。"} if status == "accepted" else {}),
            )
    except Exception as error:
        return error_result(action, error)
