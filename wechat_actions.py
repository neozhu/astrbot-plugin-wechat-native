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
    LABEL_KEYLESS,
    LABEL_METHODS,
    catalog_applied,
    catalog_edit_hash,
    contact_label_ids,
    contact_label_version,
    label_edit,
    label_receipt,
    label_set_hash,
    label_set_matches,
    label_set_target,
    legacy_label_target,
    read_contact_for_labels,
    read_label_catalog,
)
from .moments import MOMENT_ACTIONS, recover_moment
from .native_client import NativeAPIError, valid_message_page
from .tool_support import ToolError, context, encode, error_result, result, submit_or_recover_send

FINAL = {
    "success",
    "permission_denied",
    "configuration_error",
    "failed",
    "not_available",
    "already_recalled",
    "recall_window_expired",
    "not_eligible",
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
LABELS_ACCEPTED = "微信已受理标签设置，联系人标签待微信同步。"
LABELS_CONFIRMED = "当前联系人标签已符合请求。"
LABELS_UNCONFIRMED = "设置结果尚未确认。"


class WeChatActions:
    def __init__(self, adapter):
        self.adapter = adapter
        self.tasks = set()
        self.label_set_lock = asyncio.Lock()

    async def inspect(self, row, operation=None):
        if row["action"] == "set_labels":
            value, _ = await self.inspect_label_set(row, operation)
            return value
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
                elif action in LABEL_METHODS:
                    labels = await read_label_catalog(self.adapter.client)
                    if catalog_applied(row, labels):
                        self.adapter.state.finish_action(row["key"], "success")
                        return result(action, "success", message="已核对当前标签状态。")
                    return result(action, "needs_review")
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
                code = payload.get("code")
                if recall and code == "recall_window_expired":
                    status = "recall_window_expired"
                elif recall and (code == "not_eligible" or payload.get("status") == "not_eligible"):
                    status = "not_eligible"
                elif recall and payload.get("status") in {"not_self", "unavailable"}:
                    status = "not_recallable"
                else:
                    status = "permission_denied" if code == "permission_denied" else "failed"
            else:
                status = "needs_review"
            self.adapter.state.finish_action(row["key"], status, operation["id"])
            if recall and status in {"success", "already_recalled"}:
                self.adapter.state.recall(row["thread"], row["server_id"], row["target"])
            return result(action, status, **(fields if status == "success" else {}))
        except Exception:
            self.adapter.state.finish_action(row["key"], "needs_review")
            return result(row["action"], "needs_review")

    def label_sets_use_key(self):
        native_version = getattr(self.adapter.client, "native_version", None)
        return native_version is None or native_version < (4, 2, 0)

    async def inspect_label_set(self, row, operation=None, *, ctx=None, data=None):
        store = self.adapter.state
        if row["own_sender"] != self.adapter.bot_self_id:
            return label_set_result("needs_review"), False
        if row["status"] in FINAL or row["status"] == "state_confirmed":
            return label_set_result(row["status"], row["operation_id"]), False
        client = self.adapter.admin_client
        if client is None or client.account_id != row["account"]:
            return result("set_labels", "configuration_error"), False

        can_retry = False
        try:
            if operation is None:
                await client.open()
                if row["operation_id"]:
                    operation = await client.operation(row["operation_id"])
                elif not (
                    row["param_hash"].startswith(LABEL_KEYLESS) or row["legacy_key_missing"]
                ):
                    try:
                        operation = await client.contact_mutation_by_key(row["key"])
                    except NativeAPIError as error:
                        if error.status != 404:
                            raise
                        if not self.label_sets_use_key():
                            store.mark_legacy_action_key_missing(row["key"])
            if operation is not None:
                return self.record_label_set_receipt(row, operation)
            if data is not None and label_set_matches(row, **data):
                item = await read_contact_for_labels(ctx, data["username"])
                context(ctx.event, friends=True)
                labels = contact_label_ids(item)
                if (
                    labels is not None
                    and not item.get("labelsTruncated")
                    and set(labels) == set(data["label_ids"])
                ):
                    store.finish_action(row["key"], "state_confirmed")
                    return label_set_result("state_confirmed"), False
                can_retry = True
        except NativeAPIError as error:
            if error.status in {401, 403}:
                return error_result("set_labels", error), False
        except ToolError as error:
            if error.status == "permission_denied":
                return error_result("set_labels", error), False
        store.finish_action(row["key"], "needs_review")
        return label_set_result("needs_review"), can_retry

    def record_label_set_receipt(self, row, operation):
        action, store = "set_labels", self.adapter.state
        operation_id = operation.get("id")
        if (
            operation.get("accountId") != row["account"]
            or operation.get("kind") != "contact_mutation"
            or not isinstance(operation_id, str)
            or not 1 <= len(operation_id) <= 512
            or (row["operation_id"] and operation_id != row["operation_id"])
        ):
            raise ToolError("needs_review")
        if not row["operation_id"]:
            store.finish_action(row["key"], "needs_review", operation_id)

        payload = operation.get("result")
        if not isinstance(payload, dict) or payload.get("action") != action:
            raise ToolError("needs_review")
        state = operation.get("state")
        remote = payload.get("remoteOutcome")
        if not isinstance(state, str) or not isinstance(remote, str):
            raise ToolError("needs_review")
        peer = payload.get("peerId")
        if peer is not None and (
            not isinstance(peer, str)
            or row["target"] not in {label_set_target(peer), legacy_label_target(peer)}
            or ("labelIds" in payload and not label_set_matches(row, peer, payload["labelIds"]))
        ):
            raise ToolError("needs_review")
        if state == "partial" or remote == "partial" or payload.get("partial") is True:
            store.finish_action(row["key"], "needs_review", operation_id)
            return label_set_result("partial", operation_id), False
        if state == "succeeded" and remote == "accepted":
            if peer is None or "labelIds" not in payload:
                raise ToolError("needs_review")
            status = "success"
        elif state in PENDING:
            status = "pending"
        elif state == "failed" and remote in {"not_attempted", "rejected"}:
            status = "permission_denied" if payload.get("code") == "permission_denied" else "failed"
        else:
            status = "needs_review"
        store.finish_action(row["key"], status, operation_id)
        can_retry = state == "needs_review" or status in {"failed", "permission_denied"}
        return label_set_result(status, operation_id), can_retry

    async def recover(self):
        store = self.adapter.state
        for row in store.pending_actions(self.adapter.native_config.account_id):
            if self.adapter.stopped:
                return
            async with self.adapter.loop_guard.gate(row["thread"]):
                if row["action"] in {"pin_message", "unpin_message"}:
                    from .group_pins import review

                    await review(self.adapter, row)
                elif row["action"] in MOMENT_ACTIONS:
                    current = store.action_intent(row["account"], row["thread"], row["trigger"])
                    await recover_moment(self.adapter, current)
                elif row["action"] in LABEL_ACTIONS:
                    async with self.label_set_lock:
                        current = store.action_intent(row["account"], row["thread"], row["trigger"])
                        await self.inspect(current)
                else:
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
            if not valid_message_page(page.get("items"), 20):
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
            elif error.code in {"recall_window_expired", "not_eligible"}:
                status = error.code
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

    async def change_label(self, ctx, action, *, retry_unconfirmed=False, **params):
        target, data = label_edit(action, **params)
        if action == "set_labels":
            if type(retry_unconfirmed) is not bool:
                raise ToolError("invalid_request")
            if data["username"].endswith("@openim"):
                return result(action, "not_available", message="企微联系人不支持普通微信标签。")
            async with self.label_set_lock:
                return await self.set_contact_labels(ctx, target, data, retry_unconfirmed)
        from .contact_actions import check_panel_edit

        store = self.adapter.state
        existing = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        if existing:
            if existing["action"] != action or existing["target"] != target:
                raise ToolError("invalid_request")
            value = await self.inspect(existing)
            value["replayed"] = True
            return value
        param_hash = catalog_edit_hash(data)
        for previous in store.pending_label_actions(ctx.account):
            if previous["action"] != action or previous["target"] != target:
                continue
            prior = await self.inspect(previous)
            if (
                prior["status"] not in FINAL
                or prior["status"] == "success"
                and previous["param_hash"] == param_hash
            ):
                return prior
        client = self.adapter.admin_client
        if client is None:
            raise ToolError("configuration_error")
        await client.open()
        context(ctx.event, friends=True)
        await check_panel_edit(ctx, action, target)
        context(ctx.event, friends=True)
        key, row, fresh = self.claim(ctx, action, target, param_hash)
        if not fresh:
            return await self.inspect(row)
        try:
            operation = await client.change_contact_label(LABEL_METHODS[action], **data)
        except NativeAPIError as error:
            return await self.mutation_error(row, error)
        return await self.settle(ctx, row, operation)

    async def set_contact_labels(self, ctx, target, data, retry_unconfirmed, *, item=None):
        from .contact_actions import check_panel_edit

        context(ctx.event, friends=True)
        action, store = "set_labels", self.adapter.state
        existing = store.action_intent(ctx.account, ctx.thread, ctx.message_id)
        if existing:
            if existing["action"] != action or existing["target"] not in {
                target,
                legacy_label_target(data["username"]),
            }:
                raise ToolError("invalid_request")
            value, _ = await self.inspect_label_set(existing, ctx=ctx, data=data)
            if value["ok"] and not label_set_matches(existing, **data):
                return label_change_not_submitted()
            value["replayed"] = True
            return value
        previous = store.recent_label_set(
            ctx.account, target, legacy_label_target(data["username"])
        )
        if previous and previous["status"] in {"pending", "needs_review"}:
            prior, can_retry = await self.inspect_label_set(previous, ctx=ctx, data=data)
            if prior["ok"] and not label_set_matches(previous, **data):
                return label_change_not_submitted()
            definite_failure = prior["status"] in {"failed", "permission_denied"} and can_retry
            if retry_unconfirmed:
                if not (can_retry and label_set_matches(previous, **data)):
                    return prior
            elif not definite_failure:
                return prior
        elif retry_unconfirmed:
            raise ToolError("invalid_request")
        await check_panel_edit(ctx, "labelIds", data["username"])
        client = self.adapter.admin_client
        if client is None or client.account_id != ctx.account:
            raise ToolError("configuration_error")
        await client.open()
        if item is None:
            item = await read_contact_for_labels(ctx, data["username"])
        elif set(contact_label_ids(item)) == set(data["label_ids"]):
            return label_set_result("state_confirmed")
        version = contact_label_version(item)
        context(ctx.event, friends=True)
        keyed = self.label_sets_use_key()
        key, row, fresh = self.claim(
            ctx, action, target, label_set_hash(data["label_ids"], keyed=keyed)
        )
        if not fresh:
            value, _ = await self.inspect_label_set(row, ctx=ctx, data=data)
            return value
        try:
            operation = await client.set_contact_labels(
                **data, version=version, key=key if keyed else None
            )
        except NativeAPIError as error:
            if 400 <= error.status < 500 and error.status not in {408, 429}:
                return await self.mutation_error(row, error)
            operation = None
        operation_id = operation.get("id") if operation else None
        if not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 512:
            value, _ = await self.inspect_label_set(row, ctx=ctx, data=data)
            return value
        return await self.settle(ctx, row, operation)


def label_change_not_submitted():
    return result(
        "set_labels", "needs_review", message="已核对上次操作，本次标签变更未提交，请同步后再确认。"
    )


def label_set_result(status, operation_id=None):
    fields = {}
    if operation_id and status in {"pending", "success"}:
        fields["operationId"] = operation_id
    if status == "state_confirmed":
        status = "success"
        fields["message"] = LABELS_CONFIRMED
    elif status == "success":
        fields["message"] = LABELS_ACCEPTED
    elif status == "needs_review":
        fields["message"] = LABELS_UNCONFIRMED
    return result("set_labels", status, **fields)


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
                if action in LABEL_METHODS:
                    async with actions.label_set_lock:
                        return encode(await actions.change_label(ctx, action, **params))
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
            status = await submit_or_recover_send(
                ctx,
                key,
                previous,
                submit=lambda: adapter.client.send_pat(
                    ctx.thread,
                    target,
                    key,
                    reference_message_id=ctx.message_id if target == ctx.sender else None,
                ),
                is_conflict=lambda error: error.code == "idempotency_conflict",
            )
            return _pat_result(status, replayed=previous is not None)
    except ToolError as error:
        if error.status == "ambiguous_target":
            return encode(result(SEND_PAT, error.status, message="请明确要拍一拍的当前群成员。"))
        return encode(error_result(SEND_PAT, error))
    except Exception as error:
        return encode(error_result(SEND_PAT, error))
