"""Dashboard group directory and account-scoped group operations."""

import asyncio
import secrets
from dataclasses import replace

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
WRITES = set(CHANGES) | {"pin", "add", "remove"}
MANAGERS = {"name", "notice", "clear", "add", "remove", "friends"}
CATEGORIES = ("joined", "unknown", "hidden")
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


def _hidden_key(scope):
    return "group_hidden:" + scope


def classify(group, hidden_rooms):
    if group.get("deleted") or group.get("isInGroup") is False:
        return None
    if group.get("roomId") in hidden_rooms:
        return "hidden"
    if group.get("isInGroup") is True:
        return "joined"
    return "unknown"


def role(group, username):
    if username == group.get("ownerId"):
        return "群主"
    admins = group.get("administratorIds")
    if not isinstance(admins, list) or not group.get("ownerId"):
        return "身份未知"
    return "管理员" if username in admins else "普通成员"


def summary(group, cfg, username, *, hidden=False):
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
        hidden=bool(hidden),
        category=classify(group, {room} if hidden else ()),
    )


class GroupPanel:
    def __init__(self, kv):
        self.kv = kv
        self.locks = {}
        self.secret = secrets.token_hex(32)
        self.sync_interval = 0.15
        self._active_syncs = {}

    async def _load_hidden(self, scope):
        record = await self.kv.get_kv_data(_hidden_key(scope), {})
        if not isinstance(record, dict):
            return set()
        rooms = record.get("rooms")
        if not isinstance(rooms, list):
            return set()
        return {r for r in rooms if _valid_room(r)}

    async def _save_hidden(self, scope, rooms):
        await self.kv.put_kv_data(_hidden_key(scope), {"rooms": sorted(rooms)})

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
            allowed.update({"search", "cursor", "category"})
            allowed.remove("room")
        elif action in ("members", "friends"):
            allowed.update({"search", "cursor"})
        elif action == "sync_status":
            allowed.remove("room")
        elif action in WRITES:
            allowed.update({"value", "revision"})
        elif action not in ("detail", "qr", "sync", "sync_members", "settings", "hide", "unhide"):
            raise LoginError("未知群操作", 400)
        if args.keys() - allowed:
            raise LoginError("群聊请求参数无效", 400)
        category = "joined"
        if action == "list":
            category = args.get("category", "joined")
            if not isinstance(category, str) or category not in CATEGORIES:
                raise LoginError("分类参数无效", 400)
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
            async with NativeClient(cfg.api_url, cfg.account_id, token) as client:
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
                    hidden_rooms = await self._load_hidden(scope)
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
                        summary(g, cfg, username, hidden=g.get("roomId") in hidden_rooms)
                        for g in hydrated
                        if classify(g, hidden_rooms) == category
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

    async def room(self, client, cfg, admin, scope, username, args):
        room, action = args.get("room"), args["action"]
        if not _valid_room(room):
            raise LoginError("群 ID 无效", 400)
        hidden_rooms = await self._load_hidden(scope)
        group = await client.group(room)
        item = summary(group, cfg, username, hidden=room in hidden_rooms)
        if item["room"] != room:
            raise LoginError("群身份或成员状态已变化", 409)
        if action in ("hide", "unhide"):
            if group.get("deleted") or group.get("isInGroup") is False:
                if room in hidden_rooms:
                    hidden_rooms.discard(room)
                    await self._save_hidden(scope, hidden_rooms)
                return {
                    "ok": True,
                    "hidden": False,
                    "category": None,
                    "outcome": "deleted" if group.get("deleted") else "left",
                }
            if action == "hide":
                hidden_rooms.add(room)
                await self._save_hidden(scope, hidden_rooms)
                return {"ok": True, "hidden": True, "category": "hidden"}
            hidden_rooms.discard(room)
            await self._save_hidden(scope, hidden_rooms)
            refreshed = summary(group, cfg, username, hidden=False)
            return {
                "ok": True,
                "hidden": False,
                "category": refreshed["category"],
                "group": refreshed,
            }
        if group.get("deleted") or group.get("isInGroup") is False:
            raise LoginError("群身份或成员状态已变化", 409)
        item.update(
            nick=group.get("myDisplayName"),
            notice=group.get("announcement"),
            saved=group.get("savedToContacts"),
            owner=group.get("ownerId"),
        )
        # A new detail view allows a later intentional repeat, e.g. after a member rejoins.
        supplied = args.get("revision")
        nonce = supplied[:32] if isinstance(supplied, str) else secrets.token_hex(16)
        revision = nonce + digest([self.secret, nonce, scope, item, group.get("administratorIds")])
        if action == "detail":
            return dict(group=item, revision=revision, editable=bool(admin and item["joined"]))
        if action == "settings":
            return {"pin": await client.thread_pin(room)}
        if action in MANAGERS and item["role"] not in ("群主", "管理员"):
            raise LoginError("当前账号没有群管理权限", 403)
        if action in ("sync", "sync_members"):
            op = await client.refresh_group(room, members=action == "sync_members")
            op = await poll(client, op, "metadata")
            if op.get("state") != "succeeded":
                return {"reason": "同步尚未完成，请稍后刷新。"}
            try:
                latest = await client.group(room)
                if (
                    not isinstance(latest, dict)
                    or latest.get("roomId") != room
                    or latest.get("id") != room
                    or latest.get("accountId", cfg.account_id) != cfg.account_id
                ):
                    raise NativeAPIError(502)
            except (NativeAPIError, TimeoutError):
                return {"reason": "同步后无法确认群资料，保留原分类。"}
            if latest.get("deleted"):
                return {"ok": True, "outcome": "deleted", "category": None, "group": None}
            if latest.get("isInGroup") is False:
                return {"ok": True, "outcome": "left", "category": None, "group": None}
            refreshed = summary(latest, cfg, username, hidden=room in hidden_rooms)
            return {
                "ok": True,
                "outcome": "joined" if latest.get("isInGroup") is True else "unknown",
                "category": refreshed["category"],
                "group": refreshed,
            }
        if action == "members":
            return await self.directory(client, group, username, args, scope)
        if not admin or not item["joined"]:
            raise LoginError("需要管理凭据并确认仍在群内", 403)
        if action == "friends":
            return await self.directory(client, group, username, args, scope)
        async with NativeClient(cfg.api_url, cfg.account_id, admin) as writer:
            if action == "qr":
                return image_result(await writer.group_qr(room))
            if args.get("revision") != revision:
                raise LoginError("群资料已变化，请刷新后核对", 409)
            value = args.get("value")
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

    async def directory(self, client, group, username, args, scope):
        search, cursor = self.page_args(args, scope)
        friends = args["action"] == "friends"
        room = args["room"]
        if friends:
            page = await client.contacts(limit=30, search=search, cursor=cursor, relation="friend")
        else:
            page = await client.group_members(room, search=search, cursor=cursor, limit=30)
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
            args.get("category", "joined") if args["action"] == "list" else "",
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
