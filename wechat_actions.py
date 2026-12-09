"""Durable, single-submission WeChat mutations. No confirmation state machine."""

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from datetime import datetime

from .event import targeted_pat_sender
from .friend_requests import (
    LABEL_ACTIONS,
    LABEL_METHODS,
    contact_label_version,
    label_edit,
    label_receipt,
)
from .native_client import NativeAPIError, SendError
from .tool_support import ToolError, context, encode, error_result, result

FINAL = {
    "success",
    "permission_denied",
    "configuration_error",
    "failed",
    "not_available",
    "already_recalled",
    "not_recallable",
}
SEND_PAT = "wechat_send_pat"
GROUP_SETTINGS = {
    "set_group_remark": "remark",
    "save_group_to_contacts": "save_to_contacts",
    "publish_group_announcement": "set_announcement",
    "clear_group_announcement": "clear_announcement",
}
LEGACY_GROUP_ACTIONS = {"set_my_group_nickname": "my_name", "rename_group": "rename"}
PENDING = {"queued", "running", "submitting", "received", "projecting"}


class WeChatActions:
    def __init__(self, adapter):
        self.adapter = adapter
        self.tasks = set()

    async def inspect(self, row, operation=None):
        if row["own_sender"] != self.adapter.bot_self_id:
            self.adapter.state.finish_action(row["key"], "needs_review")
            return result(row["action"], "needs_review")
        if row["status"] in FINAL:
            return result(row["action"], row["status"])
        action = row["action"]
        recall = action == "recall_own_message"
        contact_label = action in LABEL_ACTIONS
        client = self.adapter.client if recall else self.adapter.admin_client
        if client is None:
            return result(row["action"], "configuration_error")
        await client.open()
        try:
            if operation is None:
                if row["operation_id"]:
                    operation = await client.operation(row["operation_id"])
                elif action == "set_labels":
                    operation = await client.contact_mutation_by_key(row["key"])
                elif action in LEGACY_GROUP_ACTIONS:
                    # Native v4.1 removed this route. Older servers can still recover by key.
                    operation = await client.group_mutation_by_key(row["key"])
                else:
                    return result(row["action"], "needs_review")
            payload = operation.get("result")
            kind = "contact_mutation" if contact_label else "group_mutation"
            if recall:
                kind = "message_recall"
            if (
                operation.get("accountId") != row["account"]
                or operation.get("kind") != kind
                or not isinstance(operation.get("id"), str)
                or not operation["id"]
                or len(operation["id"]) > 512
                or (row["operation_id"] and row["operation_id"] != operation["id"])
                or not isinstance(payload, dict)
            ):
                raise ToolError("needs_review")
            fields = {}
            if contact_label:
                if payload.get("action") != action:
                    raise ToolError("needs_review")
                if operation.get("state") == "succeeded":
                    matches, fields = label_receipt(row, payload)
                    if not matches:
                        raise ToolError("needs_review")
                    if action == "set_labels":
                        fields["message"] = "微信已受理标签设置，联系人标签待微信同步。"
            elif recall:
                if (
                    payload.get("messageId") != row["target"]
                    or payload.get("threadId") != row["thread"]
                    or payload.get("serverId") != row["server_id"]
                ):
                    raise ToolError("needs_review")
            elif (
                payload.get("action")
                != (LEGACY_GROUP_ACTIONS.get(row["action"]) or GROUP_SETTINGS.get(row["action"]))
                or payload.get("targetId") != row["target"]
                or payload.get("groupId", row["thread"]) != row["thread"]
            ):
                raise ToolError("needs_review")
            state, remote = operation.get("state"), payload.get("remoteOutcome")
            accepted = {"accepted", "confirmed"} if recall else {"accepted"}
            if action in {"create_label", "rename_label"}:
                accepted.add("not_applicable")
            if (
                state == "succeeded"
                and remote in accepted
                and (
                    contact_label
                    or payload.get("profileProjection") in {"complete", "partial", "pending"}
                )
                and (not recall or payload.get("status") in {"recalled", "already_recalled"})
            ):
                status = (
                    "already_recalled"
                    if recall and payload.get("status") == "already_recalled"
                    else "success"
                )
            elif state in PENDING:
                status = "pending"
            elif state == "failed" and remote in {"not_attempted", "rejected"}:
                status = (
                    "not_recallable"
                    if recall
                    and payload.get("status") in {"not_self", "unavailable", "not_eligible"}
                    else (
                        "permission_denied"
                        if payload.get("code") == "permission_denied"
                        else "failed"
                    )
                )
            else:
                status = "needs_review"
            self.adapter.state.finish_action(row["key"], status, operation["id"])
            if recall and status in {"success", "already_recalled"}:
                self.adapter.state.recall(row["thread"], row["server_id"], row["target"])
            return result(action, status, **(fields if status == "success" else {}))
        except Exception:
            self.adapter.state.finish_action(row["key"], "needs_review")
            return result(row["action"], "needs_review")

    async def recover(self):
        for row in self.adapter.state.pending_actions(self.adapter.native_config.account_id):
            if self.adapter.stopped:
                return
            async with self.adapter.loop_guard.gate(row["thread"]):
                await self.inspect(row)

    async def recall(self, ctx, message_id):
        action, store = "recall_own_message", self.adapter.state
        if ctx.sender not in self.adapter.native_config.wechat_action_admins:
            raise ToolError("permission_denied")
        existing = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        if existing:
            if existing["action"] != action:
                raise ToolError("invalid_request")
            value = await self.inspect(existing)
            value.update(
                replayed=True, message="这条请求已有操作记录，本次未再次执行；返回原操作状态"
            )
            return value
        if (
            not isinstance(message_id, str)
            or len(message_id) > 512
            or any(unicodedata.category(c) == "Cc" for c in message_id)
        ):
            raise ToolError("invalid_request")
        if not message_id:
            page = await self.adapter.client.messages(ctx.thread, limit=20)
            if not isinstance(page.get("items"), list) or len(page["items"]) > 20:
                raise ToolError("not_available")
            candidates = []
            for item in page["items"]:
                if not isinstance(item, dict):
                    raise ToolError("not_available")
                if item.get("deleted") is True:
                    continue
                if item.get("accountId") != ctx.account or item.get("threadId") != ctx.thread:
                    raise ToolError("permission_denied")
                if item.get("direction") == "outgoing" and item.get("senderId") in (
                    None,
                    self.adapter.bot_self_id,
                ):
                    candidates.append(item)
            if not candidates:
                raise ToolError("ambiguous_target", "no_own_message")
            if len(candidates) > 1:
                # History can contain many own messages. Resolve "the last one"
                # by its actual timestamp, never by incidental response order.
                dated = []
                for item in candidates:
                    try:
                        created = datetime.fromisoformat(item["createdAt"])
                    except (KeyError, TypeError, ValueError):
                        raise ToolError("ambiguous_target", "message_time_unknown") from None
                    if created.tzinfo is None:
                        raise ToolError("ambiguous_target", "message_time_unknown")
                    dated.append((created, item))
                newest = max(created for created, _ in dated)
                candidates = [item for created, item in dated if created == newest]
                if len(candidates) != 1:
                    raise ToolError("ambiguous_target", "latest_message_time_tied")
            message_id = candidates[0].get("id")
            if not isinstance(message_id, str) or not 1 <= len(message_id) <= 512:
                raise ToolError("ambiguous_target")
            selected_server = candidates[0].get("serverId")
        else:
            selected_server = None
        target = await self.adapter.client.message(message_id)
        if (
            target.get("id") != message_id
            or target.get("accountId") != ctx.account
            or target.get("threadId") != ctx.thread
        ):
            raise ToolError("permission_denied")
        if selected_server is not None and target.get("serverId") != selected_server:
            raise ToolError("needs_review")
        if target.get("direction") != "outgoing" or target.get("senderId") not in (
            None,
            self.adapter.bot_self_id,
        ):
            raise ToolError("not_recallable")
        if target.get("recall") is not None or store.message_status(message_id) == "recalled":
            return result(action, "already_recalled")
        server_id = target.get("serverId")
        if (
            not isinstance(server_id, str)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", server_id)
            or int(server_id) > 18446744073709551615
        ):
            raise ToolError("not_recallable")
        if not store.recall_target_matches(ctx.account, message_id, ctx.thread, server_id):
            raise ToolError("needs_review")
        context(ctx.event, write=True)
        param_hash = hashlib.sha256(server_id.encode()).hexdigest()
        key = (
            "astrbot-action-"
            + hashlib.sha256(
                json.dumps(
                    [ctx.account, ctx.thread, ctx.message_id, action, message_id, param_hash]
                ).encode()
            ).hexdigest()
        )
        fresh = store.claim_action(
            ctx.account,
            ctx.thread,
            ctx.message_id,
            action,
            key,
            param_hash,
            message_id,
            server_id,
            self.adapter.bot_self_id,
            time.time(),
        )
        row = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        if not fresh:
            return await self.inspect(row)
        try:
            operation = await self.adapter.client.recall_message(message_id, server_id, key)
        except NativeAPIError as error:
            if error.code in {"recall_identity_mismatch", "recall_target_changed"}:
                status = "needs_review"
            elif error.code == "message_recalled":
                status = "already_recalled"
            elif error.code == "recall_target_unavailable":
                status = "not_recallable"
            elif 400 <= error.status < 500 and error.status not in {408, 429}:
                status = error_result(action, error)["status"]
            else:
                status = "needs_review"
            store.finish_action(key, status)
            return result(action, status)
        return await self.inspect(row, operation)

    async def change_group(self, ctx, action, value):
        if (
            action != "set_my_group_nickname"
            and ctx.sender not in self.adapter.native_config.wechat_action_admins
        ):
            raise ToolError("permission_denied")
        store = self.adapter.state
        existing = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        if existing:
            if existing["action"] != action:
                raise ToolError("invalid_request")
            value = await self.inspect(existing)
            value.update(
                replayed=True, message="这条请求已有操作记录，本次未再次执行；返回原操作状态"
            )
            return value
        value = group_value(action, value)
        previous = store.recent_action(ctx.account, ctx.thread, action)
        if previous and previous["status"] in {"pending", "needs_review"}:
            prior = await self.inspect(previous)
            if prior["status"] not in FINAL:
                return result(
                    action, prior["status"], message="此前的操作仍在核查，本次修改尚未提交"
                )
        if (
            action == "set_my_group_nickname"
            and previous
            and time.time() - previous["created"] < 60
        ):
            raise ToolError("rate_limited")
        client = self.adapter.admin_client
        if client is None:
            raise ToolError("configuration_error")
        await client.open()
        context(ctx.event, write=True, group=True)
        param_hash = hashlib.sha256(
            (value if isinstance(value, str) else json.dumps(value)).encode()
        ).hexdigest()
        key, row, fresh = self.claim(ctx, action, ctx.thread, param_hash)
        if not fresh:
            return await self.inspect(row)
        try:
            operation = await submit_group_change(client, ctx.thread, action, value, key)
        except NativeAPIError as error:
            return await self.mutation_error(row, error)
        # Cancellation leaves the committed intent available for recovery.
        if action in GROUP_SETTINGS:
            return await self.settle(ctx, row, operation)
        return await self.inspect(row, operation)

    def claim(self, ctx, action, target, param_hash):
        store = self.adapter.state
        key = (
            "astrbot-action-"
            + hashlib.sha256(
                json.dumps(
                    [ctx.account, ctx.thread, ctx.message_id, action, target, param_hash]
                ).encode()
            ).hexdigest()
        )
        fresh = store.claim_action(
            ctx.account,
            ctx.thread,
            ctx.message_id,
            action,
            key,
            param_hash,
            target,
            None,
            self.adapter.bot_self_id,
            time.time(),
        )
        row = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        return key, row, fresh

    async def mutation_error(self, row, error):
        if 400 <= error.status < 500 and error.status not in {408, 429}:
            value = error_result(row["action"], error)
            self.adapter.state.finish_action(row["key"], value["status"])
            return value
        return await self.inspect(row)

    async def settle(self, ctx, row, operation):
        value = await self.inspect(row, operation)
        for _ in range(4):
            if value["status"] != "pending":
                break
            await asyncio.sleep(self.adapter.client.poll_interval)
            row = self.adapter.state.action_intent(ctx.account, ctx.thread, ctx.message_id)
            value = await self.inspect(row)
        return value

    async def change_label(self, ctx, action, **params):
        store = self.adapter.state
        target, data = label_edit(action, **params)
        existing = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        if existing:
            if existing["action"] != action or existing["target"] != target:
                raise ToolError("invalid_request")
            value = await self.inspect(existing)
            value["replayed"] = True
            return value
        previous = store.recent_action(ctx.account, ctx.thread, action, target=target)
        if previous and previous["status"] in {"pending", "needs_review"}:
            prior = await self.inspect(previous)
            if prior["status"] not in FINAL:
                return prior
        client = self.adapter.admin_client
        if client is None:
            raise ToolError("configuration_error")
        await client.open()
        version = (
            await contact_label_version(ctx, data["username"]) if action == "set_labels" else None
        )
        context(ctx.event, friends=True)
        param_hash = hashlib.sha256(json.dumps(data).encode()).hexdigest()
        key, row, fresh = self.claim(ctx, action, target, param_hash)
        if not fresh:
            return await self.inspect(row)
        try:
            if action == "set_labels":
                operation = await client.set_contact_labels(**data, version=version, key=key)
            else:
                operation = await client.change_contact_label(LABEL_METHODS[action], **data)
        except NativeAPIError as error:
            return await self.mutation_error(row, error)
        return await self.settle(ctx, row, operation)


def group_value(action, value):
    if action == "clear_group_announcement":
        return None
    if action == "save_group_to_contacts":
        if type(value) is not bool:
            raise ToolError("invalid_request")
        return value
    if not isinstance(value, str):
        raise ToolError("invalid_request")
    text = value.strip()
    if action == "publish_group_announcement":
        valid = 0 < len(text) <= 2000 and all(
            char in "\n\r\t" or unicodedata.category(char) != "Cc" for char in text
        )
    else:
        limit = 256 if action == "set_group_remark" else 512
        valid = (
            (bool(text) or (action == "set_group_remark" and value == ""))
            and len(text.encode()) <= limit
            and all(unicodedata.category(char) != "Cc" for char in text)
        )
    if not valid:
        raise ToolError("invalid_request")
    return text


async def submit_group_change(client, thread, action, value, key):
    if action == "rename_group":
        return await client.rename_group(thread, value, key)
    if action == "set_my_group_nickname":
        return await client.set_my_group_name(thread, value, key)
    if action == "set_group_remark":
        return await client.set_group_setting(thread, remark=value)
    if action == "save_group_to_contacts":
        return await client.set_group_setting(thread, savedToContacts=value)
    if action == "publish_group_announcement":
        return await client.publish_group_announcement(thread, value, key)
    return await client.clear_group_announcement(thread)


def group_admin_context(event):
    ctx = context(event, write=True, group=True)
    if ctx.sender not in ctx.adapter.native_config.wechat_action_admins:
        raise ToolError("permission_denied")
    return ctx


async def run_group_qr(event):
    from .adapter import track_send_task

    try:
        ctx = group_admin_context(event)
        if event.is_admin() is not True:
            raise ToolError("permission_denied")
        client = ctx.adapter.admin_client
        if client is None:
            raise ToolError("configuration_error")
        async with track_send_task(ctx.adapter), ctx.adapter.loop_guard.gate(ctx.thread):
            group_admin_context(event)
            await client.open()
            data = await client.group_qr(ctx.thread)
            group_admin_context(event)
            return data
    except Exception as error:
        if isinstance(error, ToolError) and error.reason == "loop_cooldown":
            return None
        return error_result("group_qr", error)["message"]


async def run_action(event, action, value=None, **params):
    task, actions = asyncio.current_task(), None
    options = (
        {"friends": True}
        if action in LABEL_ACTIONS
        else {"write": True, "group": action != "recall_own_message"}
    )
    try:
        ctx = context(event, **options)
        actions = ctx.adapter.actions
        actions.tasks.add(task)
        async with ctx.adapter.loop_guard.gate(ctx.thread):
            ctx = context(event, **options)
            if action == "recall_own_message":
                return encode(await actions.recall(ctx, **params))
            if action in LABEL_ACTIONS:
                return encode(await actions.change_label(ctx, action, **params))
            return encode(await actions.change_group(ctx, action, value))
    except Exception as error:
        return encode(error_result(action, error))
    finally:
        if actions:
            actions.tasks.discard(task)


def _pat_result(status: str, *, replayed: bool = False) -> str:
    if status == "accepted":
        message = "已返回这条请求原有的拍一拍回执。" if replayed else "微信已接受拍一拍。"
        return encode(result(SEND_PAT, status, message=message, replayed=replayed))
    return encode(result(SEND_PAT, status))


async def _pat_group_target(ctx, name: str) -> str:
    page = await ctx.adapter.history.members(ctx, name, 50, "")
    name_fields = ("username", "displayName", "roomDisplayName", "mentionName", "nickname", "alias")
    matches = {
        member["username"]
        for member in page["items"]
        if any(member[field] == name for field in name_fields)
    }
    if page["hasMore"] or len(matches) != 1:
        raise ToolError("ambiguous_target")
    return matches.pop()


async def run_pat(event, target: str) -> str:
    from .adapter import track_send_task

    try:
        ctx = context(event, send=True)
        adapter = ctx.adapter
        if targeted_pat_sender(event.message_obj.raw_message, adapter.bot_self_id) is not None:
            raise ToolError("permission_denied")
        if (
            not isinstance(target, str)
            or len(target.encode()) > 256
            or any(unicodedata.category(c) == "Cc" for c in target)
        ):
            raise ToolError("invalid_request")
        target = target.strip() or ctx.sender
        if not ctx.thread.endswith("@chatroom") and target != ctx.thread:
            raise ToolError("permission_denied")
        async with (
            track_send_task(adapter),
            adapter.loop_guard.gate(ctx.thread),
            adapter._send_lock,
        ):
            ctx = context(event, send=True)
            identity = [
                ctx.account, adapter.meta().id, ctx.thread, ctx.message_id, adapter.bot_self_id
            ]
            key = "astrbot-pat-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            store = adapter.state
            previous = store.send_record(key)
            if previous and previous["state"] in {"accepted", "failed"}:
                return _pat_result(previous["state"], replayed=True)
            if not previous:
                if target != ctx.sender:
                    target = await _pat_group_target(ctx, target)
                    lookup = await adapter.client.group_member(ctx.thread, target)
                    member = lookup.get("member")
                    if (
                        lookup.get("groupId") != ctx.thread
                        or lookup.get("username") != target
                        or lookup.get("state") != "present"
                        or not isinstance(member, dict)
                        or member.get("username") != target
                    ):
                        raise ToolError("permission_denied")
                source = event.message_obj.raw_message
                latest = await adapter.client.message(ctx.message_id)
                context(event, send=True)
                identity_fields = (
                    "id", "accountId", "threadId", "senderId", "serverId", "direction"
                )
                if (
                    any(latest.get(field) != source.get(field) for field in identity_fields)
                    or latest.get("recall") is not None
                    or event.get_extra("wechat_native_quote_invalidated")
                ):
                    raise ToolError("permission_denied")
                store.begin_send(key, ctx.message_id, ctx.thread)
            send_id = previous["send_id"] if previous else None
            try:
                receipt = (
                    await adapter.client.send_intent_receipt(ctx.thread, key, send_id)
                    if previous
                    else await adapter.client.send_pat(
                        ctx.thread,
                        target,
                        key,
                        reference_message_id=ctx.message_id if target == ctx.sender else None,
                    )
                )
            except SendError as error:
                status = "failed" if error.state in {"failed", "cancelled"} else "needs_review"
                store.finish_send(key, status, error.send_id)
                return _pat_result(status)
            except NativeAPIError as error:
                if previous or error.code == "idempotency_conflict":
                    store.finish_send(key, "needs_review", send_id)
                    return _pat_result("needs_review")
                store.finish_send(key, "failed")
                raise
            store.finish_send(key, "accepted", receipt["id"])
            store.mark_message(ctx.message_id, "replied")
            adapter.loop_guard.outgoing(ctx.thread, key, "", trigger=ctx.message_id)
            return _pat_result("accepted", replayed=previous is not None)
    except ToolError as error:
        if error.status == "ambiguous_target":
            return encode(result(SEND_PAT, error.status, message="请明确要拍一拍的当前群成员。"))
        return encode(error_result(SEND_PAT, error))
    except Exception as error:
        return encode(error_result(SEND_PAT, error))
