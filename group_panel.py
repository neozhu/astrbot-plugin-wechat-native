"""Dashboard group directory and account-scoped group operations."""

import asyncio
import secrets
from dataclasses import replace

from . import group_pins
from .config import NativeConfig
from .connection_probe import identity_hash
from .login_session import LoginError
from .native_client import NativeAPIError, NativeClient
from .own_profile import digest, image_result
from .tool_support import ToolError
from .wechat_actions import GROUP_SETTINGS, LEGACY_GROUP_ACTIONS, group_value, submit_group_change

CHANGES = {
    "name": "rename_group",
    "nick": "set_my_group_nickname",
    "remark": "set_group_remark",
    "saved": "save_group_to_contacts",
    "notice": "publish_group_announcement",
    "clear": "clear_group_announcement",
}
DIRECT = {"approval", "promote", "demote", "unpin"}
WRITES = DIRECT | set(CHANGES) | {"pin", "add", "remove"}
MANAGERS = {"name", "notice", "clear", "add", "remove", "friends", "unpin"}
MAX_SYNC_PAGES = 100
MAX_SYNC_GROUPS = 1000
HYDRATE_CONCURRENCY = 8
UNKNOWN = {"status": "needs_review", "reason": "操作结果待核对，请刷新查看，勿重复提交。"}


def _valid_room(room):
    return (
        isinstance(room, str)
        and room.endswith("@chatroom")
        and len(room) <= 512
        and "/" not in room
        and "\\" not in room
    )


def role(group, username):
    if username == group.get("ownerId"):
        return "群主"
    admins = group.get("administratorIds")
    if not isinstance(admins, list) or not group.get("ownerId"):
        return "身份未知"
    return "管理员" if username in admins else "普通成员"


def permission_key(scope, room, member=None):
    field = "approval" if member is None else "administrator"
    return "group:" + digest([scope, room, field, member])


def pending_key(scope, room):
    return "group:" + digest([scope, room, "pending_permissions"])


def summary(group, cfg, username):
    room = group.get("roomId")
    if (
        not _valid_room(room)
        or group.get("id") != room
        or group.get("accountId", cfg.account_id) != cfg.account_id
    ):
        raise LoginError("群资料身份不匹配", 409)
    mode = cfg.group_reply_mode
    rule = {
        "disabled": "群回复已关闭",
        "mention": "仅 @ 回复",
        "all": "全部回复",
        "probability": "概率回复",
    }[mode]
    if mode != "disabled" and cfg.allowed_groups and room not in cfg.allowed_groups:
        rule = "白名单外"
    return dict(
        room=room,
        name=group.get("name") or group.get("displayName") or room,
        role=role(group, username),
        rule=rule,
        joined=group.get("isInGroup") is True,
        remark=group.get("remark"),
    )


class GroupPanel:
    def __init__(self, kv):
        self.kv = kv
        self.locks = {}
        self.secret = secrets.token_hex(32)
        self.sync_interval = 0.15
        self._active_syncs = {}

    async def _verify_identity(self, client, bot, cfg):
        server = (await client.status()).get("serverId")
        account = await client.account()
        username = account.get("ownUsername")
        if (
            not isinstance(server, str)
            or not server
            or not isinstance(username, str)
            or not username
            or account.get("authenticated") is not True
            or account.get("id") != cfg.account_id
        ):
            raise LoginError("请确认当前微信登录身份", 409)
        scope = digest([bot["id"], identity_hash(cfg), server, username])
        return scope, username

    async def _hydrate_group(self, client, cfg, raw, sem):
        if (
            not isinstance(raw, dict)
            or raw.get("deleted")
            or type(raw.get("isInGroup")) is bool
        ):
            return raw
        room = raw.get("roomId")
        if (
            not _valid_room(room)
            or raw.get("id") != room
            or raw.get("accountId", cfg.account_id) != cfg.account_id
        ):
            return raw
        async with sem:
            try:
                detail = await client.group(room)
            except (NativeAPIError, TimeoutError):
                return raw
        if (
            isinstance(detail, dict)
            and detail.get("roomId") == room
            and detail.get("id") == room
            and detail.get("accountId", cfg.account_id) == cfg.account_id
        ):
            return detail
        return raw

    async def handle(self, bot, args):
        action = args.get("action")
        allowed = {"bot_id", "action", "scope", "room"}
        if not isinstance(action, str):
            raise LoginError("群聊请求参数无效", 400)
        if action == "cancel_sync":
            if args.keys() - {"bot_id", "action"}:
                raise LoginError("群聊请求参数无效", 400)
            event = self._active_syncs.get(bot["id"])
            if event:
                event.set()
            return {"ok": True}
        if action == "list":
            allowed.update({"search", "cursor"})
            allowed.remove("room")
        elif action in ("members", "friends"):
            allowed.update({"search", "cursor"})
        elif action == "sync_status":
            allowed.remove("room")
        elif action in WRITES:
            allowed.update({"value", "revision"})
        elif action not in ("detail", "qr", "sync", "sync_members", "settings", "pins"):
            raise LoginError("未知群操作", 400)
        if args.keys() - allowed:
            raise LoginError("群聊请求参数无效", 400)
        cfg = NativeConfig.from_dict(bot)
        token = await asyncio.to_thread(cfg.load_token)
        admin = None
        if cfg.admin_token_file:
            try:
                admin = await asyncio.to_thread(
                    replace(cfg, token="", token_file=cfg.admin_token_file).load_token
                )
            except ValueError:
                pass
        try:
            async with NativeClient.from_config(cfg, token) as client:
                if action == "sync_status":
                    if bot["id"] in self._active_syncs:
                        return {"reason": "群状态同步正在进行中，请稍候。"}
                    return await self._sync_status(client, bot, cfg, args)
                async with self.locks.setdefault(bot["id"], asyncio.Lock()):
                    scope, username = await self._verify_identity(client, bot, cfg)
                    if args.get("scope", scope if action == "list" else None) != scope:
                        raise LoginError("账号已变化，请刷新群列表", 409)
                    if action != "list":
                        return await self.room(client, cfg, admin, scope, username, args)
                    search, cursor = self.page_args(args, scope)
                    try:
                        page = await client.search_groups(search, limit=30, cursor=cursor)
                    except NativeAPIError as error:
                        if not search and not cursor and error.status in (400, 422):
                            return dict(
                                items=[],
                                scope=scope,
                                editable=bool(admin),
                                cursor="",
                                can_enumerate=False,
                            )
                        raise
                    sem = asyncio.Semaphore(HYDRATE_CONCURRENCY)
                    hydrated = await asyncio.gather(
                        *(self._hydrate_group(client, cfg, g, sem) for g in page["items"])
                    )
                    items = [
                        summary(g, cfg, username)
                        for g in hydrated
                        if not g.get("deleted") and g.get("isInGroup") is not False
                    ]
                    return dict(
                        items=items,
                        scope=scope,
                        editable=bool(admin),
                        cursor=self.cursor(args, scope, page.get("nextCursor")),
                        can_enumerate=True,
                    )
        except ToolError:
            raise LoginError("请检查输入内容和长度", 400) from None
        except NativeAPIError as error:
            if error.status in (401, 403):
                return {"reason": "Native 权限不足，请检查凭据。"}
            if error.status in (404, 405):
                return {"reason": "资料不存在或当前 Native 版本不支持此操作。"}
            return {"reason": "群聊请求失败，请检查连接后刷新。"}

    async def _sync_status(self, client, bot, cfg, args):
        if bot["id"] in self._active_syncs:
            return {"reason": "群状态同步正在进行中，请稍候。"}
        cancel_event = asyncio.Event()
        self._active_syncs[bot["id"]] = cancel_event
        try:
            scope, _ = await self._verify_identity(client, bot, cfg)
            if args.get("scope") != scope:
                raise LoginError("账号已变化，请刷新群列表", 409)
            seen_rooms = set()
            seen_cursors = set()
            cursor = ""
            pages = 0
            checked = joined = left = deleted = unknown = failed = 0
            partial = False
            hydrate_sem = asyncio.Semaphore(HYDRATE_CONCURRENCY)
            while pages < MAX_SYNC_PAGES:
                if cancel_event.is_set():
                    partial = True
                    break
                if pages > 0:
                    cur_scope, _ = await self._verify_identity(client, bot, cfg)
                    if cur_scope != scope:
                        raise LoginError("账号已变化，请刷新群列表", 409)
                try:
                    page = await client.search_groups("", limit=30, cursor=cursor)
                except NativeAPIError as err:
                    if pages == 0 and err.status in (400, 404, 405, 422):
                        return {
                            "unsupported": True,
                            "reason": "当前 Native 不支持全量列举，请进入具体群聊后使用单群同步。",
                        }
                    if pages == 0:
                        raise
                    partial = True
                    break
                except TimeoutError:
                    if pages == 0:
                        return {"reason": "群列表读取超时，请稍后重试。"}
                    partial = True
                    break
                pages += 1
                for raw in page.get("items") or []:
                    if cancel_event.is_set() or checked >= MAX_SYNC_GROUPS:
                        partial = True
                        break
                    room = raw.get("roomId") if isinstance(raw, dict) else None
                    if not _valid_room(room) or room in seen_rooms:
                        continue
                    seen_rooms.add(room)
                    if not raw.get("deleted") and type(raw.get("isInGroup")) is not bool:
                        raw = await self._hydrate_group(client, cfg, raw, hydrate_sem)
                    if raw.get("deleted") or raw.get("isInGroup") is False:
                        continue
                    if checked > 0 and self.sync_interval > 0:
                        await asyncio.sleep(self.sync_interval)
                    if cancel_event.is_set():
                        partial = True
                        break
                    cur_scope, _ = await self._verify_identity(client, bot, cfg)
                    if cur_scope != scope:
                        raise LoginError("账号已变化，请刷新群列表", 409)
                    checked += 1
                    if (
                        raw.get("id") != room
                        or raw.get("accountId", cfg.account_id) != cfg.account_id
                    ):
                        failed += 1
                        continue
                    try:
                        op = await client.refresh_group(room, members=False)
                        op = await poll(client, op, "metadata")
                        if op.get("state") != "succeeded":
                            failed += 1
                            continue
                        latest = await client.group(room)
                        if (
                            not isinstance(latest, dict)
                            or latest.get("roomId") != room
                            or latest.get("id") != room
                            or latest.get("accountId", cfg.account_id) != cfg.account_id
                        ):
                            failed += 1
                            continue
                    except (NativeAPIError, TimeoutError):
                        failed += 1
                        continue
                    if latest.get("deleted"):
                        deleted += 1
                    elif latest.get("isInGroup") is False:
                        left += 1
                    elif latest.get("isInGroup") is True:
                        joined += 1
                    else:
                        unknown += 1
                if partial:
                    break
                next_cursor = page.get("nextCursor") or ""
                if not next_cursor:
                    break
                if next_cursor in seen_cursors or pages >= MAX_SYNC_PAGES:
                    partial = True
                    break
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            return dict(
                ok=True,
                checked=checked,
                joined=joined,
                left=left,
                deleted=deleted,
                unknown=unknown,
                failed=failed,
                partial=partial,
            )
        finally:
            self._active_syncs.pop(bot["id"], None)

    async def review_permissions(self, scope, group, pending):
        """Only a successful metadata refresh can resolve an uncertain permission change."""
        room = group["roomId"]
        approval = permission_key(scope, room)
        admins = group.get("administratorIds")
        known = isinstance(admins, list) and all(isinstance(uid, str) and uid for uid in admins)
        admin_keys = {permission_key(scope, room, uid) for uid in admins} if known else set()
        verified = False
        remaining = []
        for key in pending:
            intent = await self.kv.get_kv_data(key, {})
            if intent.get("status") != "needs_review":
                continue
            current = (
                group.get("joinApproval")
                if key == approval
                else (key in admin_keys if known else None)
            )
            if type(current) is not bool or current is not intent.get("desired"):
                remaining.append(key)
                continue
            await self.kv.put_kv_data(key, {**intent, "status": "accepted"})
            verified = True
        if remaining != pending:
            await self.kv.put_kv_data(pending_key(scope, room), remaining)
        return remaining, verified

    async def room(self, client, cfg, admin, scope, username, args):
        room, action = args.get("room"), args["action"]
        if not _valid_room(room):
            raise LoginError("群 ID 无效", 400)
        group = await client.group(room)
        item = summary(group, cfg, username)
        if item["room"] != room or group.get("deleted") or group.get("isInGroup") is False:
            raise LoginError("群身份或成员状态已变化", 409)
        advanced = (client.native_version or ()) >= (4, 15, 0)
        pending, verified = [], False
        sync = action in ("sync", "sync_members")
        if advanced and (sync or action == "detail"):
            pending = await self.kv.get_kv_data(pending_key(scope, room), [])
        if sync or pending:
            try:
                op = await client.refresh_group(room, members=action == "sync_members")
                op = await poll(client, op, "metadata")
                if op.get("state") != "succeeded":
                    raise NativeAPIError(502)
                latest = await client.group(room)
                if (
                    not isinstance(latest, dict)
                    or latest.get("roomId") != room
                    or latest.get("id") != room
                    or latest.get("accountId", cfg.account_id) != cfg.account_id
                ):
                    raise NativeAPIError(502)
            except (NativeAPIError, TimeoutError):
                if sync:
                    return {"reason": "同步后无法确认群资料，保留原列表。"}
            else:
                if latest.get("deleted") or latest.get("isInGroup") is False:
                    if not sync:
                        raise LoginError("群身份或成员状态已变化", 409)
                    outcome = "deleted" if latest.get("deleted") else "left"
                    return {"ok": True, "outcome": outcome, "removed": True, "group": None}
                group = latest
                item = summary(group, cfg, username)
                if pending and item["joined"]:
                    pending, verified = await self.review_permissions(scope, group, pending)
                if sync:
                    return dict(
                        ok=True,
                        outcome="joined" if item["joined"] else "unknown",
                        removed=False,
                        group=item,
                        verified=verified,
                    )
        item.update(
            nick=group.get("myDisplayName"),
            notice=group.get("announcement"),
            saved=group.get("savedToContacts"),
            owner=group.get("ownerId"),
        )
        item["advanced"] = advanced
        item["approval"] = (
            group.get("joinApproval") if type(group.get("joinApproval")) is bool else None
        )
        if action in DIRECT or action == "pins":
            if not item["advanced"]:
                raise LoginError("需要 Native v4.15.0 或更高版本", 400)
            if not item["joined"]:
                raise LoginError("请先同步群身份", 403)
            if action == "pins":
                pins = await group_pins.list_pins(client, room)
                pending, verified = await self.review_unpins(scope, room, pins)
                return {
                    "verified": verified,
                    "items": [
                        {
                            "selection": self.pin_selection(scope, room, p),
                            "summary": group_pins.preview(p),
                            "pending": str(p["id"]) in pending,
                        }
                        for p in pins
                    ],
                }
            if action != "unpin" and item["role"] != "群主":
                raise LoginError("仅群主可操作", 403)
        # A new detail view allows a later intentional repeat, e.g. after a member rejoins.
        supplied = args.get("revision")
        nonce = supplied[:32] if isinstance(supplied, str) else secrets.token_hex(16)
        revision = nonce + digest([self.secret, nonce, scope, item, group.get("administratorIds")])
        if action == "detail":
            approval = permission_key(scope, room)
            item["approvalPending"] = approval in pending
            item["administratorPending"] = any(k != approval for k in pending)
            return dict(
                group=item,
                revision=revision,
                editable=bool(admin and item["joined"]),
                verified=verified,
            )
        if action == "settings":
            return {"pin": await client.thread_pin(room)}
        if action in MANAGERS and item["role"] not in ("群主", "管理员"):
            raise LoginError("当前账号没有群管理权限", 403)
        if action == "members":
            return await self.directory(client, group, username, args, scope)
        if not admin or not item["joined"]:
            raise LoginError("需要管理凭据并确认仍在群内", 403)
        if action == "friends":
            return await self.directory(client, group, username, args, scope)
        async with NativeClient.from_config(cfg, admin) as writer:
            if action == "qr":
                return image_result(await writer.group_qr(room))
            if args.get("revision") != revision:
                raise LoginError("群资料已变化，请刷新后核对", 409)
            value = args.get("value")
            if action in DIRECT:
                return await self.direct_change(
                    client, writer, scope, group, action, value, revision
                )
            if action in CHANGES:
                value = group_value(CHANGES[action], value)
            elif action == "pin":
                if type(value) is not bool:
                    raise LoginError("置顶参数无效", 400)
            else:
                if (
                    not isinstance(value, str)
                    or not value
                    or len(value) > 256
                    or value in (username, ".", "..")
                    or "/" in value
                ):
                    raise LoginError("成员标识无效", 400)
                if action == "remove" and role(group, value) != "普通成员":
                    raise LoginError("不能移除此成员", 403)
                person = (
                    await client.contact(value)
                    if action == "add"
                    else await client.group_member(room, value)
                )
                if (
                    validate_person(person, cfg.account_id, room) != value
                    or person.get("deleted")
                    or (action == "add" and person.get("relation") != "friend")
                ):
                    raise LoginError("成员身份已变化", 409)
            return await self.change(writer, scope, room, action, value, revision)

    def pin_selection(self, scope, room, pin):
        return digest([self.secret, scope, room, pin["id"], pin["serverId"], pin["messageId"]])

    @staticmethod
    def unpin_key(scope, room):
        return "group:" + digest([scope, room, "unpin"])

    async def review_unpins(self, scope, room, pins):
        # A complete list is authoritative even after a lost response or a restart.
        key = self.unpin_key(scope, room)
        previous = await self.kv.get_kv_data(key, {})
        current = {str(p["id"]) for p in pins}
        pending = {k: v for k, v in previous.items() if k in current}
        if pending != previous:
            await self.kv.put_kv_data(key, pending)
        return pending, pending != previous

    async def unpin(self, client, writer, scope, room, selection):
        pins = await group_pins.list_pins(client, room)
        pending, _ = await self.review_unpins(scope, room, pins)
        pin = next((p for p in pins if self.pin_selection(scope, room, p) == selection), None)
        if not pin:
            raise LoginError("置顶消息已变化，请刷新", 409)
        target = str(pin["id"])
        if target in pending:
            return UNKNOWN
        key = self.unpin_key(scope, room)
        intent = digest([pin["serverId"], pin["messageId"]])
        await self.kv.put_kv_data(key, {**pending, target: intent})
        try:
            reply = await writer.unpin_message(room, pin["id"])
            confirmed = group_pins.same_pin(reply, pin)
        except NativeAPIError as error:
            if group_pins.rejected(error):
                await self.kv.put_kv_data(key, pending)
                return {"reason": "取消置顶被拒绝，请核对群权限及目标。"}
            confirmed = False
        if confirmed:
            await self.kv.put_kv_data(key, pending)
            return {"status": "accepted"}
        try:
            pins = await group_pins.list_pins(client, room)
        except NativeAPIError:
            return UNKNOWN
        remaining, _ = await self.review_unpins(scope, room, pins)
        return UNKNOWN if target in remaining else {"status": "accepted", "verified": True}

    async def direct_change(self, client, writer, scope, group, action, value, revision):
        room = group["roomId"]
        if action == "approval":
            if type(value) is not bool or type(group.get("joinApproval")) is not bool:
                raise LoginError("请同步群资料后核对入群审批", 409)
            current = group["joinApproval"]
            desired = value
            target = None
        elif action == "unpin":
            return await self.unpin(client, writer, scope, room, value)
        else:
            if (
                not isinstance(value, str)
                or not value
                or len(value) > 256
                or value in (".", "..", group.get("ownerId"))
                or "/" in value
                or "\\" in value
                or role(group, value) not in ("管理员", "普通成员")
            ):
                raise LoginError("成员身份无效", 400)
            lookup = await client.group_member(room, value)
            person = lookup.get("member")
            if (
                lookup.get("groupId") != room
                or lookup.get("accountId", client.account_id) != client.account_id
                or lookup.get("username") != value
                or lookup.get("state") != "present"
                or not isinstance(person, dict)
                or person.get("username") != value
                or person.get("id", value) != value
                or person.get("deleted")
                or person.get("isInGroup") is False
            ):
                raise LoginError("成员身份已变化", 409)
            current = role(group, value) == "管理员"
            desired = action == "promote"
            target = value
        key = permission_key(scope, room, target)
        index = pending_key(scope, room)
        pending = await self.kv.get_kv_data(index, [])
        previous = await self.kv.get_kv_data(key, {})
        signature = digest([revision, action, value])
        if previous.get("status") == "needs_review":
            if key not in pending:
                await self.kv.put_kv_data(index, [*pending, key])
            return UNKNOWN
        if current == desired:
            return {"status": "accepted", "verified": True}
        if previous.get("signature") == signature and previous.get("status") == "accepted":
            return {"status": "accepted"}
        intent = dict(signature=signature, desired=desired, status="needs_review")
        # Index the hashed target first so recovery can find it even after a restart.
        pending = [k for k in pending if k != key]
        await self.kv.put_kv_data(index, [*pending, key])
        await self.kv.put_kv_data(key, intent)
        try:
            if action == "approval":
                reply = await writer.set_join_approval(room, value)
                confirmed = reply.get("required") is desired
            else:
                reply = await writer.set_group_administrator(room, value, desired)
                admins = reply.get("administratorIds")
                confirmed = (
                    isinstance(admins, list)
                    and all(isinstance(u, str) and u for u in admins)
                    and (value in admins) == desired
                )
        except NativeAPIError as error:
            confirmed = False
            if error.code != "group_change_uncertain" and (
                error.status in (400, 401, 403, 404, 422) or error.code == "group_change_rejected"
            ):
                await self.kv.put_kv_data(key, {"status": "failed"})
                await self.kv.put_kv_data(index, pending)
                return {"reason": "微信拒绝操作，请核对群权限及目标。"}
        if not confirmed:
            return UNKNOWN
        await self.kv.put_kv_data(key, {**intent, "status": "accepted"})
        await self.kv.put_kv_data(index, pending)
        return {"status": "accepted"}

    async def directory(self, client, group, username, args, scope):
        search, cursor = self.page_args(args, scope)
        friends = args["action"] == "friends"
        room = args["room"]
        if friends:
            page = await client.contacts(limit=30, search=search, cursor=cursor, relation="friend")
        else:
            page = await client.group_members(room, search=search, cursor=cursor, limit=30)
        pending = [] if friends else await self.kv.get_kv_data(pending_key(scope, room), [])
        items = []
        for row in page["items"]:
            if row.get("deleted"):
                continue
            uid = validate_person(row, client.account_id, room)
            if friends and (uid == username or row.get("relation") != "friend"):
                continue
            items.append(
                dict(
                    uid=uid,
                    name=row.get("roomDisplayName")
                    or row.get("displayName")
                    or row.get("nickname")
                    or uid,
                    me=uid == username,
                    role="" if friends else role(group, uid),
                    pending=bool(pending) and permission_key(scope, room, uid) in pending,
                )
            )
        return dict(items=items, cursor=self.cursor(args, scope, page.get("nextCursor")))

    def cursor(self, args, scope, value):
        if not value:
            return ""
        binding = [
            self.secret,
            scope,
            args["action"],
            args.get("room"),
            args.get("search", ""),
            value,
        ]
        return digest(binding) + value

    def page_args(self, args, scope):
        search, cursor = args.get("search", ""), args.get("cursor", "")
        if (
            not isinstance(search, str)
            or len(search.encode()) > 256
            or not isinstance(cursor, str)
            or len(cursor) > 4160
            or self.cursor(args, scope, cursor[64:]) != cursor
        ):
            raise LoginError("搜索或分页参数无效", 400)
        return search, cursor[64:]

    async def change(self, writer, scope, room, action, value, revision):
        # Keep only digests and operation identifiers, never group text or member names.
        field = {"clear": "notice", "remove": "add"}.get(action, action)
        key = "group:" + digest([scope, room, field, value if field == "add" else None])
        previous = await self.kv.get_kv_data(key, {})
        signature = digest([revision, action, value])
        if previous.get("status") == "accepted" and previous.get("signature") == signature:
            return {"status": "accepted"}
        if previous.get("status") in ("needs_review", "partial"):
            intent = previous
            if not intent.get("operation"):
                return UNKNOWN
            try:
                op = await writer.operation(intent["operation"])
            except NativeAPIError:
                return UNKNOWN
            if op.get("id") != intent["operation"]:
                return UNKNOWN
        else:
            token = secrets.token_hex(16)
            intent = dict(key=token, signature=signature, action=action, status="needs_review")
            await self.kv.put_kv_data(key, intent)
            try:
                if action in CHANGES:
                    op = await submit_group_change(writer, room, CHANGES[action], value, token)
                elif action == "pin":
                    op = await writer.thread_pin(room, value)
                else:
                    op = await writer.change_group_member(
                        room, value, token, remove=action == "remove"
                    )
            except NativeAPIError as error:
                if error.status in (400, 401, 403, 404, 405, 413, 422):
                    await self.kv.put_kv_data(key, dict(intent, status="failed"))
                    raise
                return UNKNOWN
            if not valid_operation(op, writer.account_id):
                return UNKNOWN
            intent["operation"] = op["id"]
            await self.kv.put_kv_data(key, intent)
        try:
            op = await poll(writer, op, "group_mutation")
        except NativeAPIError:
            return UNKNOWN
        result = op.get("result") or {}
        original = intent["action"]
        actions = {
            **LEGACY_GROUP_ACTIONS,
            **GROUP_SETTINGS,
            "add": "add_members",
            "remove": "remove_members",
            "pin": "pin",
        }
        expected = actions[CHANGES.get(original, original)]
        if (
            not isinstance(result, dict)
            or result.get("groupId", room) != room
            or result.get("targetId") != room
            or result.get("action") != expected
        ):
            return UNKNOWN
        if op.get("state") == "failed" and result.get("remoteOutcome") in (
            "rejected",
            "not_attempted",
        ):
            await self.kv.put_kv_data(key, dict(intent, status="failed"))
            return {"reason": "操作未成功，请检查微信权限和输入内容。"}
        if original in ("add", "remove"):
            if result.get("memberOutcome") == "partial":
                await self.kv.put_kv_data(key, dict(intent, status="partial"))
                return {**UNKNOWN, "status": "partial"}
            members = result.get("members")
            if (
                result.get("memberOutcome") != "accepted"
                or result.get("unconfirmedMembers")
                or not isinstance(members, list)
                or len(members) != 1
                or not isinstance(members[0], dict)
                or members[0].get("username") != value
            ):
                return UNKNOWN
        if op.get("state") != "succeeded" or result.get("remoteOutcome") != "accepted":
            return UNKNOWN
        await self.kv.put_kv_data(key, dict(intent, status="accepted"))
        if intent["signature"] != signature:
            return {"reason": "上次操作已受理，请刷新后重新核对。"}
        return {"status": "accepted"}


def validate_person(row, account, room):
    uid = row.get("username")
    if (
        not isinstance(uid, str)
        or not uid
        or row.get("id") != uid
        or row.get("accountId", account) != account
        or row.get("groupId", room) != room
        or row.get("threadId", room) != room
    ):
        raise LoginError("成员身份不匹配", 409)
    return uid


def valid_operation(op, account):
    return (
        op.get("accountId") == account
        and isinstance(op.get("id"), str)
        and 0 < len(op["id"]) <= 512
        and op["id"] not in (".", "..")
    )


async def poll(client, op, kind):
    op_id = op.get("id")
    for attempt in range(9):
        if (
            not valid_operation(op, client.account_id)
            or op.get("id") != op_id
            or op.get("kind") != kind
        ):
            raise NativeAPIError(502)
        if op.get("state") not in ("queued", "running") or attempt == 8:
            return op
        await asyncio.sleep(client.poll_interval)
        op = await client.operation(op_id)
