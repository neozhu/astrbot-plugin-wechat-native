"""Administrator contact details and single-contact Native metadata refresh."""

import asyncio
import re
from datetime import datetime

from .friend_requests import CONTACT_RELATIONS, _hash, _opaque, _safe_label, _text, wecom_id
from .native_client import NativeAPIError
from .tool_support import ToolError, context, result

CONTACT_ID = re.compile(r"[a-zA-Z0-9_.-]{1,256}")
PROFILE_SOURCE = {
    "qq_id": "通过 QQ 号添加",
    "wechat_id_search": "搜索微信号",
    "friend_verification": "通过好友验证",
    "phone_contacts": "通过手机通讯录添加",
    "group_chat": "通过群聊添加",
    "phone_number_search": "搜索手机号",
    "contact_card": "通过名片添加",
    "people_nearby": "通过附近的人添加",
    "qr_code": "扫描二维码",
    "facebook": "通过 Facebook 联系人添加",
}
WECOM_PUBLIC_TITLES = {
    "公司",
    "公司名称",
    "企业",
    "企业名称",
    "部门",
    "职位",
    "职务",
    "company",
    "organization",
    "department",
    "position",
    "title",
    "job title",
}
WECOM_CONTACT_TEXT = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.|@|\d(?:[\s()+-]*\d){6,})", re.I)


def _profile_date(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})", value
    ):
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _wecom_profile(row):
    classification = row.get("classification")
    if not isinstance(classification, dict) or classification.get("category") != "openim":
        return []
    openim = classification.get("openIm")
    lines = openim.get("customInfo") if isinstance(openim, dict) else None
    if not isinstance(lines, list):
        return []
    output = []
    for line in lines[:20]:
        if not isinstance(line, dict):
            continue
        title, text = _text(line.get("title"), 40), _text(line.get("text"), 160)
        if title.casefold() in WECOM_PUBLIC_TITLES and text and not WECOM_CONTACT_TEXT.search(text):
            output.append({"title": title, "text": text})
    return output


def _contact_profile(row, username):
    region = row.get("region")
    saved_region = {}
    if isinstance(region, dict):
        for field in ("country", "province", "city"):
            if value := _text(region.get(field), 80):
                saved_region[field] = value
    source = row.get("source")
    source_kind = source.get("kind") if isinstance(source, dict) else None
    gender = row.get("gender")
    profile = {
        "region": saved_region or None,
        "signature": _text(row.get("signature"), 512) or None,
        "gender": gender if gender in ("male", "female") else None,
        "source": PROFILE_SOURCE.get(source_kind) if isinstance(source_kind, str) else None,
        "addedAt": _profile_date(row.get("addedAt")),
    }
    if wecom_id(username):
        profile["wecom"] = _wecom_profile(row) or None
    return profile


def refresh_status(payload):
    if not isinstance(payload, dict) or payload.get("coverage") != "known_identity":
        return "needs_review"
    if (
        payload.get("profileProjection") == "complete"
        and payload.get("failedItems") == 0
        and payload.get("recordCount") == 1
    ):
        return "success"
    return "failed"


class ContactDetails:
    def __init__(self, adapter):
        self.adapter = adapter
        self._refresh_lock = asyncio.Lock()

    async def load(self, ctx, username):
        item = await self.adapter.client.contact(username)
        context(ctx.event, friends=True)
        if (
            item.get("accountId", ctx.account) != ctx.account
            or item.get("id") != username
            or item.get("username") != username
            or item.get("deleted") is True
        ):
            raise ToolError("not_available", "contact_identity_mismatch")
        return item

    async def read(self, ctx, username, include_profile, refresh):
        action = "get_contact_details"
        if type(include_profile) is not bool or type(refresh) is not bool:
            raise ToolError("invalid_request")
        if not _opaque(username, 256) or not (CONTACT_ID.fullmatch(username) or wecom_id(username)):
            return result(
                action, "invalid_request", message="请先查询联系人并确认精确的联系人 ID。"
            )
        try:
            row = await self.load(ctx, username)
        except NativeAPIError as error:
            if error.status != 404 or error.code == "account_not_found":
                raise
            return result(
                action, "not_available", message="找不到此联系人，请先查询联系人并确认 ID。"
            )
        status, op_id = "success", None
        if refresh:
            from .adapter import track_send_task

            async with track_send_task(self.adapter), self._refresh_lock:
                status, op_id = await self.refresh(ctx, username)
                if status == "success":
                    row = await self.load(ctx, username)
        context(ctx.event, friends=True)
        relation = row.get("relation")
        if relation not in CONTACT_RELATIONS:
            relation = "unknown"
        contact = {
            "username": username,
            "displayName": _text(row.get("displayName"), 80) or username,
            "remark": _text(row.get("remark"), 160) or None,
            "relation": relation,
        }
        if alias := _text(row.get("alias"), 80):
            contact["alias"] = alias
        labels = row.get("labels")
        contact["labels"] = (
            [label for raw in labels[:20] if (label := _safe_label(raw)) is not None]
            if isinstance(labels, list)
            else None
        )
        if isinstance(labels, list) and len(labels) > 20:
            contact["labelsTruncated"] = True
        if include_profile:
            for flag in ("starred", "blocked"):
                if type(row.get(flag)) is bool:
                    contact[flag] = row[flag]
            if isinstance(row.get("privacy"), dict):
                contact["privacy"] = {
                    key: row["privacy"][key]
                    for key in ("chatsOnly", "hideMyPosts", "hideTheirPosts")
                    if type(row["privacy"].get(key)) is bool
                }
            profile = _contact_profile(row, username)
            contact["profile"] = profile
            if any(value is None for value in profile.values()):
                contact["profileMessage"] = "空缺字段暂无资料。"
        message = (
            "已读取联系人资料。" if relation != "unknown" else "已读取资料，好友关系尚无法确认。"
        )
        fields = {}
        if refresh:
            fields.update(operationId=op_id, savedProfile=status != "success")
            if status == "pending":
                message = "联系人资料仍在同步，以下为上次保存的结果。"
            elif status == "needs_review":
                message = "暂无法确认刷新结果，以下为上次保存的资料。请勿重复提交。"
            elif status != "success":
                message = "联系人资料刷新失败，以下为上次保存的结果。"
        return result(action, status, contact=contact, message=message, dataOnly=True, **fields)

    async def refresh(self, ctx, username):
        context(ctx.event, friends=True)
        store, client = self.adapter.state, self.adapter.client
        action = "refresh_contact"
        target, revision = (
            _hash(username),
            _hash(ctx.thread, ctx.message_id, self.adapter.bot_self_id),
        )
        previous = store.friend_operation(action, target)
        resume = previous and previous["status"] in {"submitting", "pending", "needs_review"}
        if previous and not resume and previous["revision_hash"] == revision:
            return previous["status"], previous["operation_id"]
        if resume:
            key, op_id = previous["key"], previous["operation_id"]
            if not op_id:
                return "needs_review", None
        else:
            key = "astrbot-refresh-contact-" + _hash(
                ctx.account, self.adapter.meta().id, target, revision
            )
            if not store.start_friend_operation(
                action, target, revision, key, previous["key"] if previous else None
            ):
                return "needs_review", None
            op_id = None
        status = "needs_review"
        try:
            async with asyncio.timeout(min(client.request_timeout, 10)):
                op = (
                    await client.operation(op_id)
                    if op_id
                    else await client.refresh_contact(username)
                )
                for attempt in range(5):
                    received_id = op.get("id")
                    payload = op.get("result")
                    if (
                        op.get("accountId") != ctx.account
                        or op.get("kind") != "metadata"
                        or not _opaque(received_id)
                        or (op_id and received_id != op_id)
                        or (
                            isinstance(payload, dict)
                            and payload.get("contactId", username) != username
                        )
                    ):
                        status = "needs_review"
                        break
                    op_id = received_id
                    status = "pending"
                    store.finish_friend_operation(key, status, op_id)
                    state = op.get("state")
                    if state == "succeeded":
                        status = refresh_status(payload)
                        break
                    if state in {"failed", "cancelled"}:
                        status = "failed"
                        break
                    if state not in {"queued", "running"}:
                        status = "needs_review"
                        break
                    if attempt < 4:
                        await asyncio.sleep(client.poll_interval)
                        context(ctx.event, friends=True)
                        op = await client.operation(op_id)
        except TimeoutError:
            pass
        except NativeAPIError as error:
            definite_rejection = (
                not op_id and 400 <= error.status < 500 and error.status not in {408, 409, 429}
            )
            status = "failed" if definite_rejection else "needs_review"
            store.finish_friend_operation(key, status, op_id)
            if definite_rejection or error.status in {401, 403, 429}:
                raise
        store.finish_friend_operation(key, status, op_id)
        return status, op_id
