"""Authenticated Dashboard access to the selected WeChat account's contacts."""

import asyncio
import secrets
import sqlite3
import time
from contextlib import nullcontext
from dataclasses import dataclass, replace

from .config import NativeConfig
from .connection_probe import identity_hash
from .contact_actions import (
    EDITS,
    PRIVACY,
    RECEIPT_ACTIONS,
    contact_change,
    current_hash,
    edit_matches,
    panel_key,
    privacy_options,
    receipt_status,
    rejected,
    state_hash,
    tool_edit_pending,
)
from .contact_details import _contact_profile, refresh_status
from .friend_requests import (
    CONTACT_RELATIONS,
    ERROR_MESSAGES,
    LABEL_METHODS,
    FriendRequests,
    _hash,
    _incoming,
    _opaque,
    _preview,
    _safe_label,
    catalog_applied,
    contact_label_ids,
    contact_label_version,
    label_edit,
    read_label_catalog,
    wecom_id,
)
from .group_panel import poll
from .login_session import LoginError
from .native_client import MediaError, NativeAPIError, NativeClient
from .own_profile import digest, image_result
from .tool_support import ToolError

READ = {
    "list",
    "detail",
    "avatar",
    "avatars",
    "labels",
    "requests",
    "pending_count",
    "request_detail",
    "search",
    "sync",
    "sync_labels",
}
UNKNOWN = {"status": "needs_review", "reason": "结果待核对，请刷新查看，勿重复提交。"}


@dataclass(frozen=True)
class Recipient:
    scope: str
    actor: str
    target: str
    reference: str
    expires: float
    group: str
    peer: str | None


class ContactConflict(Exception):
    pass


def page_items(page, account):
    items = page.get("items")
    if (
        page.get("accountId", account) != account
        or not isinstance(items, list)
        or not all(isinstance(item, dict) for item in items)
    ):
        raise NativeAPIError(502)
    return items


def require(condition):
    if not condition:
        raise LoginError("联系人请求参数无效", 400)


def verify(condition):
    if not condition:
        raise LoginError("账号或资料已变化，请刷新核对。", 409)


def contact(row, account, target=None):
    uid = row.get("username")
    verify(
        _opaque(uid)
        and not uid.endswith("@chatroom")
        and uid == row.get("id")
        and row.get("accountId", account) == account
        and not row.get("deleted")
        and (target is None or uid == target)
        and row.get("relation") in CONTACT_RELATIONS
    )
    item = {
        key: row[key]
        for key in ("username", "nickname", "remark", "alias", "displayName", "relation")
        if isinstance(row.get(key), str)
    }
    for key in ("starred", "blocked", "privacyPending", "remarkPending"):
        if type(row.get(key)) is bool:
            item[key] = row[key]
    labels = row.get("labels")
    if contact_label_ids(row) is not None and not row.get("labelsTruncated"):
        item["labels"] = [label for t in labels if (label := _safe_label(t))]
        if len(item["labels"]) != len(labels):
            del item["labels"]
    if target:
        item["profile"] = _contact_profile(row, uid)
        privacy = row.get("privacy")
        if isinstance(privacy, dict):
            item["privacy"] = {k: privacy[k] for k in PRIVACY if type(privacy.get(k)) is bool}
    item["revision"] = digest(
        [
            uid,
            row.get("privacyVersion"),
            row.get("remark"),
            labels,
            row.get("starred"),
            row.get("blocked"),
            row.get("privacy"),
        ]
    )
    item["versioned"] = _opaque(row.get("privacyVersion"))
    return item


class ContactPanel:
    def __init__(self, kv):
        self.kv = kv
        self.locks = {}
        self.refs = {}
        self.avatar_refreshes = {}
        self.secret = secrets.token_hex(32)

    def view(self, scope, revision, nonce=None):
        nonce = nonce or secrets.token_hex(12)
        return nonce + digest([self.secret, scope, revision, nonce])

    def check_view(self, args, revision):
        supplied = args.get("revision")
        if (
            not isinstance(supplied, str)
            or len(supplied) != 88
            or supplied != self.view(args["scope"], revision, supplied[:24])
        ):
            raise ContactConflict

    def cursor(self, scope, args, value):
        if not value:
            return ""
        if not isinstance(value, str) or len(value) > 8192:
            raise NativeAPIError(502)
        return (
            digest(
                [
                    self.secret,
                    scope,
                    args["action"],
                    args.get("search", ""),
                    args.get("relation", "friend"),
                    args.get("direction", "incoming"),
                    value,
                ]
            )
            + value
        )

    def decode_cursor(self, scope, args):
        cursor = args.get("cursor", "")
        require(
            isinstance(cursor, str)
            and len(cursor) <= 8256
            and self.cursor(scope, args, cursor[64:]) == cursor
        )
        return cursor[64:]

    async def handle(self, bot, args, *, actor, adapter=None):
        action = args.get("action")
        require(
            isinstance(action, str)
            and action
            in READ
            | EDITS
            | LABEL_METHODS.keys()
            | {"delete_contact", "accept_request", "send_request", "delete_request"}
        )
        require(
            not args.keys()
            - {
                "bot_id",
                "scope",
                "action",
                "target",
                "targets",
                "revision",
                "search",
                "cursor",
                "relation",
                "direction",
                "value",
                "group",
                "privacy",
                "confirm",
            }
        )
        cfg = NativeConfig.from_dict(bot)
        token = await asyncio.to_thread(cfg.load_token)
        admin = None
        if cfg.admin_token_file and action not in ("avatar", "avatars"):
            try:
                admin = await asyncio.to_thread(
                    replace(cfg, token="", token_file=cfg.admin_token_file).load_token
                )
            except ValueError:
                pass
        try:
            async with NativeClient.from_config(cfg, token) as client:
                server = (await client.status()).get("serverId")
                account = await client.account()
                owner = account.get("ownUsername")
                verify(
                    isinstance(server, str)
                    and server
                    and _opaque(owner)
                    and account.get("authenticated") is True
                    and account.get("id") == cfg.account_id
                )
                scope = digest([bot["id"], identity_hash(cfg), server, owner])
                verify(args.get("scope", scope if action == "list" else None) == scope)
                initial_privacy = (client.native_version or ()) >= (4, 16, 0)

                def compatible():
                    if (
                        adapter is None
                        or getattr(adapter, "stopped", False) is True
                        or getattr(adapter, "_state_closed", False) is True
                    ):
                        return False
                    state = getattr(adapter, "state", None)
                    return (
                        getattr(adapter, "native_config", None) is not None
                        and state is not None
                        and callable(getattr(state, "pending_label_actions", None))
                        and callable(getattr(state, "recent_label_set", None))
                        and callable(getattr(state, "friend_operation", None))
                        and getattr(getattr(adapter, "actions", None), "label_set_lock", None)
                        is not None
                        and getattr(
                            getattr(adapter, "friend_requests", None), "mutation_lock", None
                        )
                        is not None
                    )

                def bound():
                    try:
                        return (
                            compatible()
                            and identity_hash(adapter.native_config) == identity_hash(cfg)
                            and adapter.state.server_id == server
                            and adapter.bot_self_id == owner
                        )
                    except (AttributeError, sqlite3.Error):
                        return False

                if action in READ:
                    result = await self.read(
                        client, args, scope, cfg.allowed_groups, actor, adapter if bound() else None
                    )
                    for item in (
                        result,
                        result.get("contact"),
                        result.get("request"),
                        *result.get("items", []),
                    ):
                        if item and "revision" in item:
                            item["revision"] = self.view(scope, item["revision"])
                    if action in ("requests", "request_detail", "search"):
                        result["initialPrivacy"] = initial_privacy
                    return dict(result, scope=scope, editable=bool(admin) and bound())
                if not admin:
                    raise LoginError("此操作需要独立的管理凭据。", 403)
                if "privacy" in args:
                    require(initial_privacy and action in ("send_request", "accept_request"))
                if not bound():
                    if (
                        adapter is not None
                        and not compatible()
                        and getattr(adapter, "stopped", False) is not True
                        and getattr(adapter, "_state_closed", False) is not True
                    ):
                        raise LoginError("插件已更新，请重启 AstrBot 后再修改联系人。", 403)
                    raise LoginError("当前机器人未连接到此账号，请待连接恢复后再修改。", 403)
                requests = action in ("send_request", "accept_request", "delete_request")
                gate = (
                    adapter.friend_requests.mutation_lock
                    if requests
                    else adapter.actions.label_set_lock
                )
                async with (
                    self.locks.setdefault(bot["id"], asyncio.Lock()),
                    gate,
                    NativeClient.from_config(cfg, admin) as writer,
                ):
                    verify((await client.status()).get("serverId") == server)
                    latest = await client.account()
                    verify(
                        bound()
                        and latest.get("ownUsername") == owner
                        and latest.get("authenticated") is True
                        and latest.get("id") == cfg.account_id
                    )
                    if requests:
                        return await self.request_change(
                            client, writer, scope, args, cfg.allowed_groups, actor, adapter
                        )
                    return await self.write(client, writer, scope, args, adapter)
        except ContactConflict:
            return {"status": "failed", "reason": "资料版本已变化，请刷新后重新确认。"}
        except MediaError:
            return {"reason": "头像暂时不可用。"}
        except ToolError as error:
            if error.reason.startswith("wecom_"):
                return {"reason": "无法核验企微共同群，请检查群 ID、白名单和成员身份。"}
            if action in LABEL_METHODS:
                return {
                    "status": "failed",
                    "reason": "请检查标签名称和 ID，名称最多 36 个单位，不含分隔符。",
                }
            return {"status": "failed", "reason": "请核对联系人参数或同步完整资料。"}
        except NativeAPIError as error:
            if error.status in (404, 405):
                return {"reason": rejection_message(error.code, error.status)}
            if error.status in (401, 403):
                return {"reason": "Native 权限不足，请检查凭据。"}
            if error.status == 409:
                return {"reason": "资料已变化，请刷新再操作。"}
            return {"reason": "联系人请求失败，请核对连接、资料及 Native 版本。"}

    async def catalog(self, client, scope, adapter):
        rows = await read_label_catalog(client)
        if adapter:
            for row in adapter.state.pending_label_actions(client.account_id):
                if (
                    row["own_sender"] == adapter.bot_self_id
                    and not row["operation_id"]
                    and catalog_applied(row, rows)
                ):
                    adapter.state.finish_action(row["key"], "success")
        key = "contact-labels:" + scope
        history = await self.kv.get_kv_data(key, {})
        if isinstance(history, dict):
            # A complete catalog can resolve a lost response even after a restart.
            ids = {_hash(t["id"]) for t in rows}
            names = {_hash(t["name"]) for t in rows}
            pairs = {digest(t) for t in rows}
            changed = False
            for intent in history.values():
                if (
                    not isinstance(intent, dict)
                    or intent.get("operation")
                    or intent.get("status") not in ("needs_review", "partial")
                ):
                    continue
                desired = intent.get("desired")
                intent_action = intent.get("action")
                if (
                    (intent_action == "create_label" and desired in names)
                    or (intent_action == "rename_label" and desired in pairs)
                    or (intent_action == "delete_label" and desired not in ids)
                ):
                    intent["status"] = "confirmed"
                    changed = True
            if changed:
                await self.kv.put_kv_data(key, history)
        return dict(items=[_safe_label(t) for t in rows], revision=digest(rows))

    async def detail_row(self, client, scope, target, action):
        request = action == "delete_request"
        missing = None
        try:
            row = await (client.contact_request(target) if request else client.contact(target))
        except NativeAPIError as error:
            if not deletion_confirmed(error, request):
                raise
            missing = error
            row = None
        if missing or (not request and is_removed(row, client.account_id, target)):
            key = panel_key(scope, action, target)
            previous = await self.kv.get_kv_data(key, {})
            if not previous.get("operation") and previous.get("status") in (
                "needs_review",
                "partial",
            ):
                await self.kv.put_kv_data(key, dict(previous, status="confirmed"))
                await self.track_removal(scope, action, target, False)
        if missing:
            raise missing
        return row

    async def track_removal(self, scope, action, target, pending):
        # Keep only the opaque Native resource ID while exact readback is needed.
        index = "contact-removals:" + digest([scope, action])
        pending_ids = await self.kv.get_kv_data(index, [])
        if pending == (target in pending_ids):
            return
        if pending:
            pending_ids.append(target)
        else:
            pending_ids.remove(target)
        await self.kv.put_kv_data(index, pending_ids)

    async def check_removals(self, client, scope, action):
        # A vanished row has no detail button. Check exact IDs on the next list
        # refresh, never infer deletion from a filtered or incomplete page.
        index = "contact-removals:" + digest([scope, action])
        pending = await self.kv.get_kv_data(index, [])
        for target in pending[:5]:
            if not _opaque(target):
                continue
            try:
                await self.detail_row(client, scope, target, action)
            except NativeAPIError:
                continue
        if len(pending) > 5:
            remaining = await self.kv.get_kv_data(index, [])
            await self.kv.put_kv_data(index, remaining[5:] + remaining[:5])

    async def sync_contact(self, client, scope, uid):
        key = panel_key(scope, "sync", uid)
        previous = await self.kv.get_kv_data(key, {})
        op_id = previous.get("operation")
        if op_id:
            try:
                op = await client.operation(op_id)
            except NativeAPIError as error:
                if error.status != 404:
                    raise
                # Only a read-only metadata refresh may replace an expired operation.
                await self.kv.put_kv_data(key, {})
                op_id = None
        if not op_id:
            op = await client.refresh_contact(uid)
        verify(
            op.get("accountId") == client.account_id
            and op.get("kind") == "metadata"
            and _opaque(op.get("id"))
            and (not op_id or op["id"] == op_id)
        )
        if not op_id:
            await self.kv.put_kv_data(key, {"operation": op["id"]})
        op = await poll(client, op, "metadata")
        payload = op.get("result") or {}
        verify(isinstance(payload, dict) and payload.get("contactId", uid) == uid)
        if op["state"] not in ("succeeded", "failed", "cancelled"):
            return "同步尚未完成，请稍后再查。"
        await self.kv.put_kv_data(key, {})
        if op["state"] != "succeeded" or refresh_status(payload) != "success":
            return "未能完整同步联系人资料，请稍后重试。"

    async def avatar(self, client, scope, username):
        try:
            try:
                return image_result(await client.contact_avatar(username))
            except NativeAPIError as error:
                if error.status != 404 or error.code != "media_not_cached":
                    raise
            # GET only reads the daemon cache. Avoid repeatedly fetching from
            # WeChat when a list redraws while a refresh is pending or failed.
            key = (scope, username)
            now = time.monotonic()
            if self.avatar_refreshes.get(key, 0) > now:
                return {"reason": "头像尚未缓存，请稍后刷新。"}
            self.avatar_refreshes.pop(key, None)
            if len(self.avatar_refreshes) >= 200:
                self.avatar_refreshes.pop(next(iter(self.avatar_refreshes)))
            self.avatar_refreshes[key] = now + 30
            op = await poll(client, await client.refresh_contact_avatar(username), "metadata")
            if op.get("state") in ("queued", "running"):
                return {"reason": "头像正在同步。", "pending": True}
            if op.get("state") == "succeeded":
                return image_result(await client.contact_avatar(username))
        except NativeAPIError as error:
            if error.status in (401, 403):
                return {"reason": "无法读取头像，请检查日常 Token 的 read 和 media 权限。"}
        except MediaError:
            return {"reason": "头像格式或大小不受支持。"}
        return {"reason": "头像暂时不可用。"}

    async def read(self, client, args, scope, allowed, actor, adapter):
        action = args["action"]
        if action in ("list", "requests") and not args.get("cursor"):
            async with self.locks.setdefault(args["bot_id"], asyncio.Lock()):
                await self.check_removals(
                    client, scope, "delete_request" if action == "requests" else "delete_contact"
                )
        if action == "request_detail":
            target = args.get("target")
            require(_opaque(target))
            async with self.locks.setdefault(args["bot_id"], asyncio.Lock()):
                item = await self.detail_row(client, scope, target, "delete_request")
            preview = request_preview(item, client.account_id)
            verify(item["id"] == target)
            if preview["friend"] and _opaque(item.get("peerId")):
                preview["username"] = item["peerId"]
            preview["history"] = [
                {"direction": entry["direction"], "message": entry["message"][:4096]}
                for entry in (item.get("history") or [])[-100:]
                if isinstance(entry, dict)
                and entry.get("direction") in ("incoming", "outgoing")
                and isinstance(entry.get("message"), str)
            ]
            return {"request": preview}
        if action in ("labels", "sync_labels"):
            if action == "sync_labels":
                op = await poll(client, await client.refresh_contact_labels(), "metadata")
                verify(op["state"] == "succeeded")
            async with (
                self.locks.setdefault(args["bot_id"], asyncio.Lock()),
                adapter.actions.label_set_lock if adapter else nullcontext(),
            ):
                return await self.catalog(client, scope, adapter)
        if action == "pending_count":
            page = await client.contact_requests(limit=1)
            page_items(page, client.account_id)
            return {"pending": page.get("pendingIncomingCount")}
        if action == "requests":
            direction = args.get("direction", "incoming")
            cursor = self.decode_cursor(scope, args)
            require(direction in ("incoming", "outgoing"))
            page = await client.contact_requests(
                cursor=cursor, direction=direction, actionable=False
            )
            verify(page.get("accountId", client.account_id) == client.account_id)
            items = [
                request_preview(r, client.account_id) for r in page_items(page, client.account_id)
            ]
            verify(all(i["direction"] == direction for i in items))
            return dict(
                items=items,
                cursor=self.cursor(scope, args, page.get("nextCursor")),
                pending=page.get("pendingIncomingCount"),
            )
        if action == "search":
            query = args.get("value")
            require(_opaque(query) and not query.endswith("@chatroom"))
            wecom = wecom_id(query)
            group = args.get("group", "")
            if wecom:
                if not (_opaque(group) and group.endswith("@chatroom") and group.count("@") == 1):
                    return {"reason": "请填写企微联系人所在的共同微信群 ID。"}
                await FriendRequests.check_wecom_source(client, allowed, group, query)
            else:
                require(not group and not query.endswith("@openim"))
            missing = {"reason": "未找到可添加的微信用户，请核对微信号。"}
            try:
                match = await client.search_contact(query, group_id=group)
            except NativeAPIError as error:
                if error.code == "wecom_context_required":
                    return {"reason": "请提供该企微联系人所在的共同微信群。"}
                if error.code == "contact_discovery_rejected" or (
                    error.status == 404 and error.code != "account_not_found"
                ):
                    return missing
                raise
            verify(
                match.get("accountId", client.account_id) == client.account_id
                and (match.get("source") == "wecom") == wecom
                and (not wecom or match.get("contactId") in (None, query))
            )
            ref, expiry = match.get("recipientRef"), match.get("expiresAt")
            name = match.get("displayName")
            if not isinstance(name, str) or not name.strip():
                return missing
            if isinstance(ref, str) and ref and ref in name:
                name = query
            result = dict(displayName=name, friend=bool(match.get("contactId")), wecom=wecom)
            now = time.time()
            if (
                result["displayName"]
                and not result["friend"]
                and _opaque(ref, 8192)
                and type(expiry) is int
                and expiry > now
            ):
                if len(self.refs) >= 128:
                    self.refs.pop(next(iter(self.refs)))
                handle = secrets.token_urlsafe(24)
                self.refs[handle] = Recipient(
                    scope,
                    actor,
                    _hash("wecom-contact", query) if wecom else _hash(query.casefold()),
                    ref,
                    min(expiry, now + 600),
                    group,
                    query if wecom else None,
                )
                result["handle"] = handle
            return result
        if action == "list":
            search, relation, cursor = (
                args.get("search", ""),
                args.get("relation", "friend"),
                self.decode_cursor(scope, args),
            )
            require(
                isinstance(search, str)
                and len(search.encode()) <= 256
                and relation in (*CONTACT_RELATIONS, "all")
                and isinstance(cursor, str)
                and len(cursor) <= 8192
            )
            page = await client.contacts(search=search, relation=relation, limit=30, cursor=cursor)
            verify(page.get("accountId", client.account_id) == client.account_id)
            items = [
                contact(r, client.account_id)
                for r in page_items(page, client.account_id)
                if not r.get("deleted")
            ]
            verify(relation == "all" or all(r["relation"] == relation for r in items))
            return dict(
                items=items,
                cursor=self.cursor(scope, args, page.get("nextCursor")),
                partial=(page.get("coverage") or {}).get("partial") is True,
            )
        if action == "avatars":
            targets = args.get("targets")
            require(
                isinstance(targets, list)
                and 1 <= len(targets) <= 3
                and all(_opaque(t) and not t.endswith("@chatroom") for t in targets)
            )

            results = await asyncio.gather(*(self.avatar(client, scope, t) for t in targets))
            return {
                "images": [r.get("image") for r in results],
                "reasons": [r.get("reason") for r in results],
                "pending": [bool(r.get("pending")) for r in results],
            }
        uid = args.get("target")
        require(_opaque(uid) and not uid.endswith("@chatroom"))
        if action == "avatar":
            return await self.avatar(client, scope, uid)
        async with self.locks.setdefault(args["bot_id"], asyncio.Lock()):
            if action == "sync":
                reason = await self.sync_contact(client, scope, uid)
                if reason:
                    return {"reason": reason}
            row = await self.detail_row(client, scope, uid, "delete_contact")
            return dict(contact=contact(row, client.account_id, uid))

    async def write(self, client, writer, scope, args, adapter):
        action, uid = args["action"], args.get("target")
        if action in LABEL_METHODS:
            page = await self.catalog(client, scope, adapter)
            self.check_view(args, page["revision"])
            if action != "create_label":
                verify(any(t["id"] == uid for t in page["items"]))
            if action == "delete_label":
                require(args.get("confirm") is True)
            target, fields = label_edit(action, label_id=uid, name=args.get("value"))
            if tool_edit_pending(adapter, action, target):
                return UNKNOWN
            if fields["name"]:
                if any(t["name"] == fields["name"] for t in page["items"]):
                    return {"status": "failed", "reason": "标签名称已存在，请换一个名称。"}
            return await self.submit(
                writer,
                scope,
                action,
                target,
                [args["revision"], fields],
                lambda _: writer.change_contact_label(LABEL_METHODS[action], **fields),
                readback=lambda: label_applied(client, action, fields),
                desired=digest({"id": uid, "name": fields["name"]})
                if action == "rename_label"
                else target,
            )
        require(
            action in EDITS | {"delete_contact"} and _opaque(uid) and not uid.endswith("@chatroom")
        )
        row = await self.detail_row(client, scope, uid, "delete_contact")
        item = contact(row, client.account_id, uid)
        self.check_view(args, item["revision"])
        verify(item["relation"] == "friend")
        if action == "delete_contact":
            require(args.get("confirm") is True)
            return await self.submit(
                writer,
                scope,
                action,
                uid,
                args["revision"],
                lambda _: writer.delete_contact(uid),
                lambda op: (
                    op["result"].get("action") == "remove_contact"
                    and op["result"].get("peerId") == uid
                ),
                readback=lambda: removed(client, action, uid),
            )
        changes = contact_change(row, action, args.get("value"))
        version = contact_label_version(row)
        field = next(iter(changes))
        if tool_edit_pending(adapter, field, uid):
            return {**UNKNOWN, "reason": "私聊工具有未确认的修改，请先核对该操作。"}
        legacy = (client.native_version or ()) < (4, 2, 0)
        if row.get("privacyPending") or row.get("remarkPending"):
            return {**UNKNOWN, "reason": "联系人资料正在同步，请稍后刷新核对。"}
        return await self.submit(
            writer,
            scope,
            field,
            uid,
            [args["revision"], changes],
            lambda k: writer.patch_contact(uid, changes, version, k if legacy else None),
            keyed=legacy,
            observed=current_hash(row, field),
            desired=state_hash(field, changes[field]),
        )

    async def request_change(self, client, writer, scope, args, allowed, actor, adapter):
        action, target = args["action"], args.get("target")
        require(_opaque(target))
        privacy = privacy_options(args["privacy"]) if "privacy" in args else None
        if privacy:
            privacy = {k: privacy.get(k, False) for k in PRIVACY}
        if action == "send_request":
            message = args.get("value", "")
            require(
                isinstance(message, str)
                and len(message.encode()) <= 4096
                and all(ord(c) >= 32 and not 127 <= ord(c) <= 159 for c in message)
            )
            ref = self.refs.get(target)
            expired = {"status": "failed", "reason": "搜索引用已失效，请重新搜索。"}
            if not ref or ref.expires <= time.time():
                return expired
            verify(ref.scope == scope and ref.actor == actor)
            if tool_edit_pending(adapter, action, ref.target):
                return UNKNOWN
            if privacy and ref.group:
                require(not privacy["chatsOnly"] and not privacy["hideMyPosts"])
            if ref.group:
                await FriendRequests.check_wecom_source(client, allowed, ref.group, ref.peer)
                if ref.expires <= time.time():
                    return expired
            return await self.submit(
                writer,
                scope,
                action,
                ref.target,
                [target, message, privacy],
                lambda k: writer.send_contact_request(ref.reference, message, k, privacy),
                lambda op: (
                    op["result"].get("action") == action
                    and (not ref.peer or op["result"].get("peerId") == ref.peer)
                ),
                keyed=True,
            )
        item = await self.detail_row(client, scope, target, "delete_request")
        preview = request_preview(item, client.account_id)
        verify(item["id"] == target)
        self.check_view(args, preview["revision"])
        version = item["version"]
        if action == "delete_request":
            require(args.get("confirm") is True)
            return await self.submit(
                writer,
                scope,
                action,
                target,
                args["revision"],
                lambda _: writer.delete_contact_request(target, version),
                lambda op: (
                    op["result"].get("action") == "delete_request"
                    and op["result"].get("requestId") == target
                ),
                readback=lambda: removed(client, action, target),
            )
        if tool_edit_pending(adapter, action, target, request_version=version):
            return UNKNOWN
        if not _incoming(item):
            return {"status": "failed", "reason": ERROR_MESSAGES["contact_request_not_actionable"]}
        if privacy and wecom_id(item.get("peerId")):
            require(not privacy["chatsOnly"] and not privacy["hideMyPosts"])
        return await self.submit(
            writer,
            scope,
            action,
            target,
            version,
            lambda k: writer.accept_contact_request(target, version, k, privacy),
            lambda op: (
                op["result"].get("action") == action and op["result"].get("requestId") == target
            ),
            keyed=True,
        )

    async def submit(
        self,
        writer,
        scope,
        action,
        target,
        params,
        send,
        valid=None,
        *,
        keyed=False,
        observed=None,
        desired=None,
        readback=None,
    ):
        # Persist only opaque identifiers and digests. Never resubmit an uncertain operation.
        key = panel_key(scope, action, target)
        signature = digest(params)
        catalog = action in LABEL_METHODS
        record = "contact-labels:" + scope if catalog else key
        history = await self.kv.get_kv_data(record, {})
        previous = history.get(key, {}) if catalog else history

        async def save(entry):
            if catalog:
                history[key] = entry
            await self.kv.put_kv_data(record, history if catalog else entry)
            if action in ("delete_contact", "delete_request"):
                pending = entry["status"] == "needs_review" and not entry.get("operation")
                await self.track_removal(scope, action, target, pending)

        replay = previous.get("status") in ("needs_review", "partial")
        if (
            replay
            and observed
            and previous.get("desired") == observed
            and not previous.get("operation")
            and not previous.get("keyed")
        ):
            await save(dict(previous, status="confirmed"))
            replay = False
        if not replay and observed and observed == desired:
            return {"status": "confirmed"}
        if previous.get("status") == "accepted" and previous.get("signature") == signature:
            return {"status": "accepted", "relationship": previous.get("relationship")}
        intent = (
            previous
            if replay
            else dict(
                signature=signature,
                action=action,
                status="needs_review",
                key=secrets.token_hex(24),
                desired=desired,
                keyed=keyed,
            )
        )
        try:
            if replay:
                if intent.get("operation"):
                    op = await writer.operation(intent["operation"])
                elif intent.get("keyed", keyed):
                    op = await writer.contact_mutation_by_key(intent["key"])
                else:
                    return UNKNOWN
            else:
                await save(intent)
                try:
                    op = await send(intent["key"])
                except NativeAPIError as error:
                    if rejected(error):
                        await save(dict(intent, status="failed"))
                        return {
                            "status": "failed",
                            "reason": rejection_message(error.code, error.status),
                        }
                    if not keyed:
                        if readback and await readback():
                            await save(dict(intent, status="confirmed"))
                            return {"status": "confirmed"}
                        return UNKNOWN
                    op = await writer.contact_mutation_by_key(intent["key"])
            if (
                not _opaque(op.get("id"))
                or op.get("accountId") != writer.account_id
                or op.get("kind") != "contact_mutation"
                or intent.get("operation", op["id"]) != op["id"]
            ):
                return UNKNOWN
            intent["operation"] = op["id"]
            await save(intent)
            op = await poll(writer, op, "contact_mutation")
        except NativeAPIError:
            return UNKNOWN
        result = op.get("result")
        if not isinstance(result, dict):
            return UNKNOWN
        expected = RECEIPT_ACTIONS.get(
            action, "remove_contact" if action == "delete_contact" else action
        )
        if result.get("action") != expected:
            return UNKNOWN
        if action in RECEIPT_ACTIONS or action == "delete_contact":
            if result.get("peerId", target) != target:
                return UNKNOWN
        if (
            action in ("delete_request", "accept_request")
            and result.get("requestId", target) != target
        ):
            return UNKNOWN
        status = receipt_status(op)
        if status in ("partial", "failed"):
            await save(dict(intent, status=status))
            if status == "partial":
                return {"status": "partial", "reason": "仅部分修改生效，请同步资料核对。"}
            return {"status": "failed", "reason": rejection_message(result.get("code"))}
        if status != "accepted":
            return UNKNOWN
        if action in RECEIPT_ACTIONS:
            if not edit_matches(result, target, action, intent["desired"]):
                return UNKNOWN
        elif catalog:
            if not label_matches(result, action, intent["desired"]):
                return UNKNOWN
        elif not valid(op):
            return UNKNOWN
        receipt = {"status": "accepted"}
        if action in ("accept_request", "send_request"):
            if result.get("wecomOutcome") == "added":
                receipt["relationship"] = (
                    "contact" if result.get("profileProjection") == "complete" else "sync_pending"
                )
            elif result.get("relationship") == "contact":
                receipt["relationship"] = "contact"
            elif action == "send_request":
                receipt["relationship"] = "requested"
        await save(dict(intent, **receipt))
        if replay and intent["signature"] != signature:
            return {"status": "reviewed", "reason": "上次操作已受理，本次未提交，请刷新确认。"}
        return receipt


async def removed(client, action, target):
    request = action == "delete_request"
    try:
        row = await (client.contact_request(target) if request else client.contact(target))
    except NativeAPIError as error:
        return deletion_confirmed(error, request)
    return not request and is_removed(row, client.account_id, target)


def deletion_confirmed(error, request):
    code = "contact_request_not_found" if request else "contact_not_found"
    return error.status == 404 and error.code in (code, "not_found")


def is_removed(row, account, target):
    return (
        row.get("accountId", account) == account
        and row.get("id") == target
        and row.get("username") == target
        and (row.get("deleted") is True or row.get("relation") == "non_contact")
    )


async def label_applied(client, action, fields):
    rows = await read_label_catalog(client)
    if action == "delete_label":
        return all(t["id"] != fields["label_id"] for t in rows)
    return any(
        t["name"] == fields["name"] and (action == "create_label" or t["id"] == fields["label_id"])
        for t in rows
    )


def rejection_message(code, status=None):
    if code == "stale_contact_version":
        return "联系人版本已变化，请刷新后重新确认。"
    if code == "invalid_recipient_reference":
        return "搜索引用无效，请重新搜索。"
    if status in (404, 405):
        return "未找到目标或当前 Native 版本不支持此操作。"
    return ERROR_MESSAGES.get(code, "操作被拒绝，请检查权限并刷新资料。")


def label_matches(payload, action, desired):
    if action == "delete_label":
        return _hash(payload.get("labelId")) == desired
    label = payload.get("label")
    if not _safe_label(label):
        return False
    if action == "create_label":
        return _hash(label["name"]) == desired
    return digest({"id": label["id"], "name": label["name"]}) == desired


def request_preview(item, account):
    verify(
        item.get("accountId", account) == account
        and _opaque(item.get("id"))
        and _opaque(item.get("version"))
        and item.get("direction") in ("incoming", "outgoing")
    )
    return dict(
        _preview(item),
        direction=item["direction"],
        actionable=_incoming(item),
        friend=item.get("isContact") is True,
        stateKey=digest([item["id"], item["version"]]),
        wecom=wecom_id(item.get("peerId")),
        revision=digest([item["id"], item["version"]]),
    )
