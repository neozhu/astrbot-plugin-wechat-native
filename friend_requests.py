"""Account-scoped contact discovery, mutations and friend request notifications."""

import asyncio
import hashlib
import json
import secrets
import time
import unicodedata
from dataclasses import dataclass

from astrbot.api import logger
from astrbot.core.star.star import star_map

from .native_client import NativeAPIError
from .state import cursor_number
from .tool_support import ToolError, context, encode, error_result, page_args, result

FRIEND_TOOLS = {
    "wechat_search_contact",
    "wechat_list_contacts",
    "wechat_get_contact_details",
    "wechat_send_friend_request",
    "wechat_list_friend_requests",
    "wechat_accept_friend_request",
    "wechat_list_contact_labels",
    "wechat_manage_contact_label",
    "wechat_set_contact_labels",
    "wechat_set_contact_remark",
    "wechat_set_contact_starred",
    "wechat_update_contact_labels",
    "wechat_get_friend_request",
}
LABEL_METHODS = {"create_label": "POST", "rename_label": "PATCH", "delete_label": "DELETE"}
LABEL_ACTIONS = {*LABEL_METHODS, "set_labels"}
WECOM_RECEIPTS = {"wecom_added", "wecom_added_pending", "wecom_request_sent"}
NOT_FOUND = {"not_found", "contact_request_not_found"}
CONTACT_RELATIONS = ("friend", "non_contact", "unknown")
ERROR_MESSAGES = {
    "stale_contact_request": "申请已变化，请重新查询后再操作。",
    "stale_recipient_reference": "搜索引用已失效，请用微信号重新搜索。",
    "contact_request_not_actionable": "这条申请当前无法接受，请重新查询待处理申请。",
    "failed": "好友申请操作未能完成。",
    "configuration_error": "好友申请写操作需要有效的 Native Admin Token。",
}


def _hash(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _opaque(value, limit=512):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and all(33 <= ord(char) <= 126 and char not in "/\\" for char in value)
        and value not in {".", ".."}
    )


def wecom_id(value):
    return (
        _opaque(value)
        and value.endswith("@openim")
        and value.count("@") == 1
        and len(value) > len("@openim")
    )


def supports_wecom(client):
    version = getattr(client, "native_version", None)
    return version is None or version >= (4, 2, 0)


def wecom_unsupported(action):
    return result(
        action, "unsupported_version", message="企微好友管理需要 Native v4.2.0 或更高版本。"
    )


def _text(value, limit):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _label_id(value):
    return type(value) is int and 0 < value < 0xFFFFFFFF


def _safe_label(value):
    if (
        isinstance(value, dict)
        and _label_id(value.get("id"))
        and (name := _text(value.get("name"), 80))
    ):
        return {"id": value["id"], "name": name}
    return None


LABEL_KEYLESS = "v1:state:"
LABEL_KEYED = "v1:key:"


def _valid_label_ids(values):
    return (
        isinstance(values, list)
        and all(_label_id(value) for value in values)
        and len(set(values)) == len(values)
    )


def label_set_hash(label_ids, *, keyed):
    return (LABEL_KEYED if keyed else LABEL_KEYLESS) + _hash(sorted(label_ids))


def label_set_target(username):
    return "v1:" + _hash(username)


def legacy_label_target(username):
    return _hash(username)


def label_set_matches(row, username, label_ids):
    if not _valid_label_ids(label_ids):
        return False
    if row["target"] == label_set_target(username):
        return row["param_hash"] in {
            label_set_hash(label_ids, keyed=True),
            label_set_hash(label_ids, keyed=False),
        }
    if row["target"] == legacy_label_target(username):
        data = {"username": username, "label_ids": label_ids}
        return row["param_hash"] == hashlib.sha256(json.dumps(data).encode()).hexdigest()
    return False


def contact_label_ids(item):
    labels = item.get("labels")
    if isinstance(labels, list) and all(isinstance(label, dict) for label in labels):
        ids = [label.get("id") for label in labels]
        if _valid_label_ids(ids):
            return ids
    return None


def label_edit(action, *, username="", label_ids=None, label_id=None, name=""):
    if action == "set_labels":
        if (
            not _opaque(username)
            or username.endswith("@chatroom")
            or not _valid_label_ids(label_ids)
        ):
            raise ToolError("invalid_request")
        return label_set_target(username), {"username": username, "label_ids": label_ids}
    if action != "create_label" and not _label_id(label_id):
        raise ToolError("invalid_request")
    if action == "delete_label":
        return _hash(label_id), {"label_id": label_id, "name": None}
    if not isinstance(name, str):
        raise ToolError("invalid_request")
    name = name.strip()
    if (
        not name
        or len(name.encode("utf-16-le")) > 72
        or any(unicodedata.category(char) == "Cc" or char in "、，；,;" for char in name)
    ):
        raise ToolError("invalid_request")
    return _hash(name if action == "create_label" else label_id), {
        "label_id": None if action == "create_label" else label_id,
        "name": name,
    }


def catalog_edit_hash(fields):
    # Keep the existing action_intents encoding, including the order of fields.
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


async def read_label_catalog(client):
    data = await client.contact_labels()
    rows = data.get("items")
    if (
        data.get("accountId", client.account_id) != client.account_id
        or not isinstance(rows, list)
        or data.get("nextCursor")
        or data.get("partial")
        or not all(
            _safe_label(t) and t.get("accountId", client.account_id) == client.account_id
            for t in rows
        )
    ):
        raise NativeAPIError(502)
    # Match exact names before applying display whitespace and length limits.
    return [{"id": t["id"], "name": t["name"]} for t in rows]


def catalog_applied(row, labels):
    action, target = row["action"], row["target"]
    if action == "delete_label":
        return all(_hash(t["id"]) != target for t in labels)
    if action == "create_label":
        return any(_hash(t["name"]) == target for t in labels)
    return any(
        _hash(t["id"]) == target
        and catalog_edit_hash({"label_id": t["id"], "name": t["name"]}) == row["param_hash"]
        for t in labels
    )


def label_receipt(row, payload):
    action = row["action"]
    if action == "delete_label":
        return _hash(payload.get("labelId")) == row["target"], {}
    label = _safe_label(payload.get("label"))
    if label is None:
        return False, {}
    fields = {"items": [label]}
    if action == "create_label":
        fields["reused"] = payload.get("reused") is True
    return catalog_applied(row, [payload["label"]]), fields


async def read_contact_for_labels(ctx, username):
    if ctx.adapter.client.account_id != ctx.account:
        raise ToolError("permission_denied")
    item = await ctx.adapter.client.contact(username)
    if (
        item.get("accountId", ctx.account) != ctx.account
        or item.get("username") != username
        or item.get("id") != username
        or item.get("deleted") is True
    ):
        raise ToolError("not_available")
    return item


def contact_label_version(item):
    version = item.get("privacyVersion")
    if not _opaque(version):
        raise ToolError("not_available")
    return version


def _incoming(item):
    return (
        item.get("direction") == "incoming"
        and item.get("actionable") is True
        and item.get("isContact") is not True
    )


def _preview(item):
    fields = {
        "requestId": item["id"],
        "displayName": _text(item.get("displayName"), 80),
        "message": _text(item.get("message"), 160),
    }
    if type(item.get("updatedAt")) is int:
        fields["updatedAt"] = item["updatedAt"]
    return {key: value for key, value in fields.items() if value != ""}


def _outcome(action, status, operation_id=None, *, replay_card=False):
    if status in WECOM_RECEIPTS:
        added = status != "wecom_request_sent"
        sync_pending = status == "wecom_added_pending"
        message = "微信已确认添加企微好友。" if added else "好友申请已提交，等待对方接受。"
        if sync_pending:
            message += "联系人资料仍待同步。"
        output = result(
            action,
            ("already_contact" if added else "already_submitted") if replay_card else "success",
            message=message,
            wecomOutcome="added" if added else "request_sent",
            syncPending=sync_pending,
        )
    elif status in ERROR_MESSAGES:
        output = result(
            action,
            status if status in {"configuration_error", "failed"} else "invalid_request",
            message=ERROR_MESSAGES[status],
            reason=status,
        )
    elif status == "contact":
        output = result(action, "success", message="已成功添加好友。")
    elif status == "submitted":
        output = result(
            action,
            "success",
            message=(
                "申请确认已提交，好友关系待微信同步。"
                if action == "accept_request"
                else "好友申请已提交，等待对方接受。"
            ),
        )
    else:
        output = result(action, status)
    if operation_id:
        output["operationId"] = operation_id
    return output


def friend_bindings():
    # Resolve the current plugin instance even when AstrBot reloads it while
    # retaining a running platform adapter.
    metadata = star_map.get(f"{__package__}.main")
    if metadata and metadata.activated:
        return getattr(metadata.star_cls, "alert_bindings", None)
    return None


@dataclass(frozen=True)
class RecipientReference:
    native: str
    target: str
    expires_at: int
    owner: tuple[str, str, int] | None = None


class FriendRequests:
    def __init__(self, adapter):
        from .contact_details import ContactDetails

        self.adapter = adapter
        self.contact_details = ContactDetails(adapter)
        self._references = {}
        self.mutation_lock = asyncio.Lock()

    @property
    def account(self):
        return self.adapter.native_config.account_id

    def reference_owner(self, ctx):
        return ctx.account, ctx.sender, self.adapter.contact_cards.generation

    @staticmethod
    async def check_wecom_source(client, allowed, group_id, peer_id, ctx=None):
        if allowed and group_id not in allowed:
            raise ToolError("permission_denied", "wecom_group_not_allowed")
        group = await client.group(group_id)
        if (
            group.get("accountId", client.account_id) != client.account_id
            or group.get("id") != group_id
            or group.get("roomId") != group_id
            or group.get("deleted") is True
            or group.get("isInGroup") is not True
        ):
            raise ToolError("permission_denied", "wecom_group_not_verified")
        if ctx is not None:
            context(ctx.event, friends=True)
        lookup = await client.group_member(group_id, peer_id)
        member = lookup.get("member")
        if (
            lookup.get("accountId", client.account_id) != client.account_id
            or lookup.get("groupId") != group_id
            or lookup.get("username") != peer_id
            or lookup.get("state") != "present"
            or not isinstance(member, dict)
            or member.get("accountId", client.account_id) != client.account_id
            or member.get("groupId", group_id) != group_id
            or member.get("threadId", group_id) != group_id
            or member.get("id") != peer_id
            or member.get("username") != peer_id
            or member.get("deleted") is True
        ):
            raise ToolError("permission_denied", "wecom_group_member_not_verified")

    async def search(self, ctx, query, group_id=""):
        action = "search_contact"
        client = self.adapter.client
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query.encode()) > 512
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in query)
        ):
            raise ToolError("invalid_request")
        query = query.strip()
        wecom = wecom_id(query)
        if group_id != "" and (
            not wecom
            or not _opaque(group_id)
            or not group_id.endswith("@chatroom")
            or group_id.count("@") != 1
            or group_id == "@chatroom"
        ):
            raise ToolError("invalid_request")
        if wecom and not supports_wecom(client):
            return wecom_unsupported(action)
        owner = self.reference_owner(ctx)
        if group_id:
            if getattr(client, "native_version", None) is None:
                return result(
                    action, "not_available", message="无法确认 Native 支持企微群来源查询。"
                )
            await self.check_wecom_source(
                client, self.adapter.native_config.allowed_groups, group_id, query, ctx
            )
            context(ctx.event, friends=True)
            if owner != self.reference_owner(ctx):
                raise ToolError("permission_denied", "login_generation_changed")
            allowed = self.adapter.native_config.allowed_groups
            if allowed and group_id not in allowed:
                raise ToolError("permission_denied", "wecom_group_not_allowed")
        try:
            item = await client.search_contact(query, group_id=group_id)
        except NativeAPIError as error:
            wecom_errors = {
                "wecom_context_required": "请提供该企微联系人所在的已确认微信群作为来源。",
                "wecom_contact_required": "请核对是否为以 @openim 结尾的企微联系人 ID。",
            }
            if error.code in wecom_errors:
                return result(
                    action, "invalid_request", reason=error.code, message=wecom_errors[error.code]
                )
            if (error.status == 404 and error.code != "account_not_found") or (
                error.code == "contact_discovery_rejected"
            ):
                return result(
                    "search_contact",
                    "success",
                    found=False,
                    message="未找到可添加的微信用户，请核对微信号。",
                )
            raise
        context(ctx.event, friends=True)
        if item.get("accountId", ctx.account) != ctx.account or (
            wecom and owner != self.reference_owner(ctx)
        ):
            raise ToolError("permission_denied")
        contact_id = item.get("contactId")
        if (item.get("source") == "wecom") != wecom or (
            wecom and contact_id is not None and contact_id != query
        ):
            raise NativeAPIError(502)
        ref, expiry = item.get("recipientRef"), item.get("expiresAt")
        name = item.get("displayName")
        if wecom and isinstance(name, str) and isinstance(ref, str) and ref and ref in name:
            name = query
        name = _text(name, 80)
        if not name:
            return result(action, "success", found=False, message="未找到微信用户。")
        fields = {"found": True, "displayName": name, "isContact": bool(contact_id)}
        now = time.time()
        if fields["isContact"]:
            message = "已是好友。"
        elif _opaque(ref, 8192) and type(expiry) is int and expiry > now:
            self._references = {
                key: value for key, value in self._references.items() if value.expires_at > now
            }
            if len(self._references) >= 128:
                self._references.pop(next(iter(self._references)))
            if wecom:
                handle = "wecom-" + secrets.token_urlsafe(24)
                expiry = min(expiry, int(now) + 600)
                saved = RecipientReference(ref, _hash("wecom-contact", query), expiry, owner)
            else:
                handle = ref
                saved = RecipientReference(ref, _hash(query.casefold()), expiry)
            self._references[handle] = saved
            fields.update(recipientRef=handle, expiresAt=expiry)
            message = "找到可申请的微信用户。"
        else:
            message = "找到微信用户，当前无法发送好友申请。"
        return result("search_contact", "success", message=message, **fields)

    async def list_contacts(self, search, relation, cursor, category=""):
        limit = 12
        page_args(limit, cursor)
        if relation not in (*CONTACT_RELATIONS, "all"):
            raise ToolError("invalid_request")
        if not isinstance(category, str) or (
            category not in ("", "starred", "blocked", "untagged")
            and not (category.isdecimal() and len(category) <= 10 and _label_id(int(category)))
        ):
            raise ToolError("invalid_request")
        if not isinstance(search, str) or len(search.encode()) > 256:
            raise ToolError("invalid_request")
        page = await self.adapter.client.contacts(
            limit=limit, relation=relation, search=search.strip(), cursor=cursor
        )
        rows, next_cursor = page.get("items"), page.get("nextCursor")
        if not isinstance(rows, list) or len(rows) > limit:
            raise NativeAPIError(502)
        if next_cursor is not None and (
            not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 8192
        ):
            raise NativeAPIError(502)
        items = []
        for row in rows:
            if not isinstance(row, dict):
                raise NativeAPIError(502)
            if row.get("deleted") is True:
                continue
            username, actual = row.get("username"), row.get("relation")
            if (
                row.get("accountId", self.account) != self.account
                or not _opaque(username)
                or row.get("id") != username
                or actual not in CONTACT_RELATIONS
                or (relation != "all" and actual != relation)
            ):
                raise NativeAPIError(502)
            item = {"username": username, "relation": actual}
            if category in ("starred", "blocked") and row.get(category) is not True:
                continue
            if category == "untagged" and (row.get("labelsTruncated") or row.get("labels") != []):
                continue
            if category.isdecimal() and int(category) not in (contact_label_ids(row) or []):
                continue
            for flag in ("starred", "blocked"):
                if type(row.get(flag)) is bool:
                    item[flag] = row[flag]
            for key in ("displayName", "alias", "remark"):
                if value := _text(row.get(key), 80):
                    item[key] = value
            labels = row.get("labels")
            if isinstance(labels, list):
                item["labels"] = [
                    label for raw in labels[:20] if (label := _safe_label(raw)) is not None
                ]
                if len(labels) > 20:
                    item["labelsTruncated"] = True
            items.append(item)
        coverage = page.get("coverage")
        return result(
            "list_contacts",
            "success",
            items=items,
            count=len(items),
            nextCursor=next_cursor,
            partial=isinstance(coverage, dict) and coverage.get("partial") is True,
            message="已查询本地联系人。" if items else "本页没有匹配的本地联系人。",
        )

    async def list_labels(self, refresh):
        action = "list_contact_labels"
        client = self.adapter.client
        if type(refresh) is not bool:
            raise ToolError("invalid_request")
        if refresh:
            op = await client.refresh_contact_labels()
            op_id = op.get("id")
            for attempt in range(5):
                if (
                    not _opaque(op_id)
                    or op.get("id") != op_id
                    or op.get("accountId") != self.account
                    or op.get("kind") != "metadata"
                ):
                    raise NativeAPIError(502)
                if op.get("state") not in {"queued", "running"} or attempt == 4:
                    break
                await asyncio.sleep(client.poll_interval)
                op = await client.operation(op_id)
            if op.get("state") != "succeeded":
                status = "pending" if op.get("state") in {"queued", "running"} else "failed"
                return result(action, status, operationId=op_id)
        page = await client.contact_labels()
        if page.get("accountId", self.account) != self.account or not isinstance(
            page.get("items"), list
        ):
            raise NativeAPIError(502)
        labels = [label for raw in page["items"] if (label := _safe_label(raw)) is not None]
        return result(
            action,
            "success",
            items=labels,
            count=len(labels),
            refreshPending=page.get("refreshPending") is True,
            dataOnly=True,
        )

    async def pages(self, search="", direction="incoming"):
        if direction not in ("incoming", "outgoing"):
            raise ToolError("invalid_request")
        incoming = direction == "incoming"
        cursor, seen = "", set()
        while True:
            page = await self.adapter.client.contact_requests(
                cursor=cursor, search=search, direction=direction, actionable=incoming
            )
            if not isinstance(page.get("items"), list):
                raise NativeAPIError(502)
            items = [
                item
                for item in page["items"]
                if isinstance(item, dict)
                and item.get("accountId", self.account) == self.account
                and _opaque(item.get("id"))
                and (_incoming(item) if incoming else item.get("direction") == "outgoing")
            ]
            yield page.get("asOfEventCursor"), items
            cursor = page.get("nextCursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or len(cursor) > 8192 or cursor in seen:
                raise NativeAPIError(502)
            seen.add(cursor)

    async def list(self, search, direction="incoming"):
        if not isinstance(search, str) or len(search) > 128:
            raise ToolError("invalid_request")
        search = search.strip()
        items, count = [], 0
        async for _, page in self.pages(search, direction):
            for item in page:
                if search.casefold() not in _text(item.get("displayName"), 512).casefold():
                    continue
                count += 1
                if len(items) < 12:
                    preview = _preview(item)
                    if direction == "outgoing":
                        preview["isContact"] = item.get("isContact") is True
                    items.append(preview)
        return result(
            "list_requests",
            "success",
            items=items,
            count=len(items),
            total=count,
            truncated=count > len(items),
            message="结果较多，请按申请人姓名缩小范围。"
            if count > len(items)
            else "查询已完成。"
            if count
            else "没有匹配的好友申请。",
        )

    async def detail(self, request_id):
        item = await self.adapter.client.contact_request(request_id)
        # v2.7.1 scopes this resource via the URL and omits accountId on the row.
        if item.get("id") != request_id or item.get("accountId", self.account) != self.account:
            raise NativeAPIError(502)
        return item

    async def mutate(self, ctx, action, *, recipient_ref="", message="", request_id=""):
        from .adapter import track_send_task

        adapter = self.adapter
        admin = adapter.admin_client
        if admin is None or admin.account_id != ctx.account:
            return _outcome(action, "configuration_error")
        async with track_send_task(adapter), self.mutation_lock:
            context(ctx.event, friends=True)
            await admin.open()
            return await self._mutate(ctx, action, admin, recipient_ref, message, request_id)

    async def send_from_card(self, ctx, message_id, message):
        from .adapter import track_send_task
        from .contact_card_tools import ADD_FROM_CARD, SHAREABLE_ID, card_context, relationship

        if not isinstance(message, str) or not message.strip():
            return result(ADD_FROM_CARD, "invalid_request", message="请明确提供好友验证消息。")
        adapter = self.adapter
        cards = adapter.contact_cards
        admin = adapter.admin_client
        async with track_send_task(adapter), self.mutation_lock:
            card_context(ctx.event, add=True)
            source = cards.locate(ctx, message_id)
            generation = cards.generation
            first = await cards.load(ctx, source, add=True)
            kind, username = first["cardKind"], first.get("username")
            wecom = kind == "wecom"
            if (
                kind not in {"personal", "wecom"}
                or (wecom and username not in (None, "") and not wecom_id(username))
                or relationship(first) == "self"
                or username == adapter.bot_self_id
            ):
                return result(ADD_FROM_CARD, "card_not_actionable")
            if relationship(first) == "friend":
                return result(ADD_FROM_CARD, "already_contact")
            if wecom and not supports_wecom(adapter.client):
                return wecom_unsupported(ADD_FROM_CARD)
            if wecom and wecom_id(username):
                try:
                    contact = await self.contact_details.load(ctx, username)
                except NativeAPIError as error:
                    if error.status != 404 or error.code == "account_not_found":
                        raise
                else:
                    if contact.get("relation") == "friend":
                        return result(ADD_FROM_CARD, "already_contact")
            await admin.open()
            fresh = await cards.load(ctx, source, add=True)
            if (
                cards.generation != generation
                or fresh["cardKind"] != kind
                or fresh.get("username") != username
            ):
                raise ToolError("card_not_found")
            if relationship(fresh) == "self":
                return result(ADD_FROM_CARD, "card_not_actionable")
            if relationship(fresh) == "friend":
                return result(ADD_FROM_CARD, "already_contact")
            peer_hash = _hash("wecom-contact", username) if wecom and wecom_id(username) else None
            if peer_hash:
                target = peer_hash
            elif (
                isinstance(username, str)
                and username.startswith("wxid_")
                and SHAREABLE_ID.fullmatch(username)
            ):
                target = _hash(username.casefold())
            else:
                target = _hash("card-message", ctx.account, source.message_id)
            outcome = await self._mutate(
                ctx,
                "send_request",
                admin,
                fresh.get("recipientRef"),
                message,
                "",
                card_target=target,
                wecom=wecom,
                peer_hash=peer_hash,
            )
        if outcome.get("wecomOutcome"):
            if outcome["status"] == "success" and outcome["wecomOutcome"] == "request_sent":
                outcome["status"] = "submitted"
            return {**outcome, "action": ADD_FROM_CARD}
        status = {
            "success": "submitted",
            "pending": "needs_review",
        }.get(outcome["status"], outcome["status"])
        if outcome.get("reason") == "stale_recipient_reference":
            status = "stale_reference"
        return result(
            ADD_FROM_CARD,
            status,
            **({"operationId": outcome["operationId"]} if outcome.get("operationId") else {}),
        )

    async def _mutate(
        self,
        ctx,
        action,
        admin,
        recipient_ref,
        message,
        request_id,
        *,
        card_target=None,
        wecom=False,
        peer_hash=None,
    ):
        store = self.adapter.state
        sending = action == "send_request"
        if sending:
            if (
                (card_target is None and not _opaque(recipient_ref, 8192))
                or not isinstance(message, str)
                or len(message.encode()) > 4096
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in message)
            ):
                raise ToolError("invalid_request")
            if card_target is None:
                selected = self._references.get(recipient_ref)
                if selected is None or selected.expires_at <= time.time():
                    self._references.pop(recipient_ref, None)
                    return _outcome(action, "stale_recipient_reference")
                if selected.owner is not None and selected.owner != self.reference_owner(ctx):
                    return _outcome(action, "stale_recipient_reference")
                recipient_ref, target = selected.native, selected.target
                if selected.owner is not None:
                    wecom, peer_hash = True, target
            else:
                target = card_target
            revision = _hash(ctx.message_id)
        else:
            if not _opaque(request_id):
                raise ToolError("invalid_request")
            target = _hash(request_id)
        existing = store.friend_operation(action, target)
        retryable = {
            "stale_contact_request",
            "stale_recipient_reference",
            "contact_request_not_actionable",
            "failed",
            "configuration_error",
            "rate_limited",
        }
        if existing and existing["status"] not in retryable:
            if existing["status"] in WECOM_RECEIPTS:
                return _outcome(
                    action,
                    existing["status"],
                    existing["operation_id"],
                    replay_card=card_target is not None,
                )
            if existing["status"] == "contact" or (sending and existing["status"] == "submitted"):
                if card_target is not None:
                    status = (
                        "already_submitted"
                        if existing["status"] == "submitted"
                        else "already_contact"
                    )
                    return _outcome(action, status, existing["operation_id"])
                return _outcome(action, existing["status"], existing["operation_id"])
            return await self.inspect(
                admin,
                action,
                existing["key"],
                existing["operation_id"],
                request_id,
                wecom=wecom,
                peer_hash=peer_hash,
            )
        if card_target is not None and not _opaque(recipient_ref, 8192):
            return _outcome(action, "stale_recipient_reference")
        if not sending:
            try:
                item = await self.detail(request_id)
            except NativeAPIError as error:
                if error.status == 404 or error.code in NOT_FOUND:
                    return _outcome(action, "contact_request_not_actionable")
                raise
            if item.get("isContact") is True:
                return _outcome(action, "contact")
            if not _incoming(item) or not _opaque(version := item.get("version")):
                return _outcome(action, "contact_request_not_actionable")
            revision = _hash(version)
            if wecom_id(peer_id := item.get("peerId")):
                peer_hash = _hash("wecom-contact", peer_id)
        if existing and existing["revision_hash"] == revision:
            return _outcome(action, existing["status"], existing["operation_id"])
        from .contact_actions import check_panel_edit

        await check_panel_edit(
            ctx,
            action,
            target if sending else request_id,
            request_version=None if sending else version,
        )
        context(ctx.event, friends=True)
        key = "astrbot-friend-" + _hash(
            ctx.account, self.adapter.meta().id, action, target, revision
        )
        previous_key = existing["key"] if existing else None
        if not store.start_friend_operation(action, target, revision, key, previous_key):
            return _outcome(action, "needs_review")
        try:
            if sending:
                op = await admin.send_contact_request(recipient_ref, message, key)
            else:
                op = await admin.accept_contact_request(request_id, version, key)
        except NativeAPIError as error:
            status = {
                "stale_contact_request": "stale_contact_request",
                "stale_recipient_reference": "stale_recipient_reference",
                "invalid_recipient_reference": "stale_recipient_reference",
                "contact_request_not_actionable": "contact_request_not_actionable",
            }.get(error.code)
            if status is None and 400 <= error.status < 500 and error.status not in {408, 409, 429}:
                status = error_result(action, error)["status"]
            if status:
                store.finish_friend_operation(key, status)
                return _outcome(action, status)
            op = None
        return await self.inspect(
            admin,
            action,
            key,
            None,
            request_id,
            op,
            refresh=True,
            wecom=wecom,
            peer_hash=peer_hash,
        )

    async def inspect(
        self,
        admin,
        action,
        key,
        op_id,
        request_id,
        op=None,
        *,
        refresh=False,
        wecom=False,
        peer_hash=None,
    ):
        store = self.adapter.state
        status = "needs_review"
        try:
            if op is None:
                if op_id:
                    try:
                        op = await admin.operation(op_id)
                    except NativeAPIError as error:
                        if error.status not in {401, 403, 404}:
                            raise
                if op is None:
                    op = await admin.contact_mutation_by_key(key)
                refresh = False
            payload = op.get("result")
            new_id = op.get("id")
            if (
                op.get("kind") != "contact_mutation"
                or op.get("accountId") != self.account
                or not _opaque(new_id)
                or (op_id and new_id != op_id)
                or not isinstance(payload, dict)
                or payload.get("action") != action
                or (request_id and payload.get("requestId", request_id) != request_id)
            ):
                raise NativeAPIError(502)
            op_id = new_id
            state, remote = op.get("state"), payload.get("remoteOutcome")
            peer = payload.get("peerId")
            if (
                request_id
                and state == "succeeded"
                and (peer_hash or wecom_id(peer))
                and (
                    payload.get("requestId") != request_id
                    or not wecom_id(peer)
                    or (peer_hash and _hash("wecom-contact", peer) != peer_hash)
                )
            ):
                raise NativeAPIError(502)
            if state in {"queued", "running", "projecting", "submitting", "received"}:
                store.finish_friend_operation(key, "pending", op_id)
                if refresh:
                    return await self.inspect(
                        admin, action, key, op_id, request_id, wecom=wecom, peer_hash=peer_hash
                    )
                status = "pending"
            elif (
                state == "succeeded"
                and remote == "accepted"
                and (wecom or (request_id and "wecomOutcome" in payload))
            ):
                if (
                    not wecom_id(peer)
                    or (peer_hash and _hash("wecom-contact", peer) != peer_hash)
                    or (request_id and payload.get("requestId") != request_id)
                ):
                    raise NativeAPIError(502)
                if payload.get("wecomOutcome") == "added":
                    status = (
                        "wecom_added"
                        if payload.get("profileProjection") == "complete"
                        else "wecom_added_pending"
                    )
                elif payload.get("wecomOutcome") == "request_sent":
                    status = "wecom_request_sent"
            elif state == "succeeded" and remote == "accepted":
                status = (
                    "contact"
                    if request_id and payload.get("relationship") == "contact"
                    else ("submitted")
                )
                if request_id and status == "submitted":
                    try:
                        if (await self.detail(request_id)).get("isContact") is True:
                            status = "contact"
                    except NativeAPIError:
                        pass
            elif state == "failed" and remote in {"not_attempted", "rejected"}:
                status = (
                    "stale_contact_request"
                    if payload.get("code") == "stale_contact_request"
                    else "failed"
                )
        except NativeAPIError:
            pass
        store.finish_friend_operation(key, status, op_id)
        return _outcome(action, status, op_id)

    async def baseline(self):
        boundary, request_hashes = None, set()
        async for cursor, items in self.pages():
            if boundary is None:
                cursor_number(cursor)
                boundary = cursor
            request_hashes.update(_hash(item["id"]) for item in items)
        self.adapter.state.save_friend_baseline(request_hashes)
        return boundary

    async def notify(self, event):
        data = event["data"]
        request_id = data.get("requestId")
        if (
            data.get("source") != "remote_sync"
            or not _opaque(request_id)
            or event.get("accountId", self.account) != self.account
        ):
            return
        bindings = friend_bindings()
        if bindings is None:
            return
        adapter = self.adapter
        bot_id = adapter.meta().id
        async with bindings.friend_lock(bot_id):
            try:
                binding = await bindings.get_friend(adapter)
            except Exception:
                # Keep the event pending if its subscription cannot be read.
                raise NativeAPIError(502) from None
            request_hash = _hash(request_id)
            if (
                not binding
                or cursor_number(event["cursor"]) <= cursor_number(binding["baseline_cursor"])
                or adapter.state.has_friend_notification(request_hash)
            ):
                return
            try:
                item = await self.detail(request_id)
            except NativeAPIError as error:
                if error.status == 404 or error.code in NOT_FOUND:
                    return
                raise
            if _incoming(item) and adapter.state.claim_friend_notification(request_hash):
                status = await bindings.sender.send_friend(binding, _preview(item))
                adapter.state.finish_friend_notification(request_hash, status)

    async def cursor_expired(self):
        bindings = friend_bindings()
        if bindings:
            try:
                binding = await bindings.get_friend(self.adapter)
                if binding:
                    await bindings.sender.send_event_cursor_expired(binding, self.adapter.meta().id)
            except Exception:
                logger.warning("WeChat Native 游标故障通知失败")


async def run_friend(event, action, **params):
    try:
        ctx = context(event, friends=True)
        service = ctx.adapter.friend_requests
        if action == "search_contact":
            output = await service.search(ctx, **params)
        elif action == "list_contacts":
            output = await service.list_contacts(**params)
        elif action == "get_contact_details":
            output = await service.contact_details.read(ctx, **params)
        elif action == "list_contact_labels":
            output = await service.list_labels(params["refresh"])
        elif action == "list_requests":
            output = await service.list(**params)
        elif action == "get_request":
            if not _opaque(params["request_id"]):
                raise ToolError("invalid_request")
            item = await service.detail(params["request_id"])
            context(event, friends=True)
            output = result(
                action,
                "success",
                items=[_preview(item)],
                actionable=_incoming(item),
                isContact=item.get("isContact") is True,
                direction=_text(item.get("direction"), 16),
                dataOnly=True,
            )
        elif action in ("remark", "starred", "update_contact_labels"):
            from .contact_actions import edit_friend

            edit = action
            if action == "update_contact_labels":
                mode = params.pop("mode")
                if mode not in ("add", "remove") or not params["value"]:
                    raise ToolError("invalid_request")
                edit = mode + "_labels"
            output = await edit_friend(ctx, edit, **params)
            output["action"] = action
        else:
            output = await service.mutate(ctx, action, **params)
    except Exception as error:
        output = error_result(action, error)
    return encode(output)
