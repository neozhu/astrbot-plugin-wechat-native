"""Versioned contact edits shared by Dashboard and authorized friend tools."""

import secrets

from astrbot.core.star.star import star_map

from .connection_probe import identity_hash
from .friend_requests import (
    LABEL_METHODS,
    _hash,
    _opaque,
    _valid_label_ids,
    contact_label_ids,
    contact_label_version,
    label_set_target,
    legacy_label_target,
    read_contact_for_labels,
    wecom_id,
)
from .native_client import NativeAPIError
from .own_profile import digest
from .tool_support import ToolError, context, result

PRIVACY = {"chatsOnly", "hideMyPosts", "hideTheirPosts"}
EDITS = {"remark", "starred", "blocked", "privacy", "add_labels", "remove_labels", "set_labels"}


def privacy_options(value):
    if (
        not isinstance(value, dict)
        or not value
        or value.keys() - PRIVACY
        or not all(type(v) is bool for v in value.values())
    ):
        raise ToolError("invalid_request")
    return value


def contact_change(row, action, value):
    if row.get("relation") != "friend" or row.get("deleted"):
        raise ToolError("not_available")
    if action == "remark":
        if not isinstance(value, str) or len(value.encode()) > 512 or not value.isprintable():
            raise ToolError("invalid_request")
        return {"remark": value.strip() or None}
    if action in ("starred", "blocked"):
        if type(value) is not bool:
            raise ToolError("invalid_request")
        if type(row.get(action)) is not bool:
            raise ToolError("not_available")
        return {action: value}
    if wecom_id(row["username"]):
        raise ToolError("not_available")
    if action == "privacy":
        privacy = privacy_options(value)
        existing = row.get("privacy")
        if not isinstance(existing, dict) or any(
            type(existing.get(k)) is not bool for k in PRIVACY
        ):
            raise ToolError("not_available")
        # Native v4.16 expects a complete object. Preserve every unedited flag.
        return {"privacy": {k: privacy.get(k, existing[k]) for k in PRIVACY}}
    if action not in ("set_labels", "add_labels", "remove_labels") or not _valid_label_ids(value):
        raise ToolError("invalid_request")
    before = contact_label_ids(row)
    if before is None or row.get("labelsTruncated"):
        raise ToolError("not_available")
    if action == "add_labels":
        value = list(dict.fromkeys(before + value))
    elif action == "remove_labels":
        value = [i for i in before if i not in value]
    return {"labelIds": value}


def state_hash(field, value):
    if field == "labelIds" and value is not None:
        value = sorted(value)
    if field == "remark":
        value = value or None
    if field == "privacy" and isinstance(value, dict):
        value = [value.get(k) for k in sorted(PRIVACY)]
    return _hash(field, value)


def current_hash(row, field):
    if field == "labelIds":
        if row.get("labelsTruncated") or contact_label_ids(row) is None:
            return None
        return state_hash(field, contact_label_ids(row))
    if field in row:
        return state_hash(field, row[field])
    return None


def matches(row, changes):
    key, value = next(iter(changes.items()))
    if key == "labelIds":
        ids = contact_label_ids(row)
        return ids is not None and not row.get("labelsTruncated") and sorted(value) == sorted(ids)
    if key == "privacy":
        return all((row.get(key) or {}).get(k) is v for k, v in value.items())
    if key == "remark":
        return key in row and (row[key] or None) == value
    return row.get(key) is value


RECEIPT_ACTIONS = {
    "remark": "update_remark",
    "starred": "star",
    "blocked": "block",
    "privacy": "update_privacy",
    "labelIds": "set_labels",
}


def rejected(error):
    return error.status in (400, 401, 403, 404, 405, 413, 422) or error.code in {
        "stale_contact_request",
        "stale_recipient_reference",
        "stale_contact_version",
        "contact_request_not_actionable",
        "invalid_recipient_reference",
    }


def receipt_status(op):
    payload = op.get("result") or {}
    remote = payload.get("remoteOutcome")
    if op.get("state") == "partial" or remote == "partial" or payload.get("partial") is True:
        return "partial"
    if op.get("state") == "failed" and remote in ("not_attempted", "rejected"):
        return "failed"
    if op.get("state") == "succeeded" and remote in ("accepted", "not_applicable"):
        return "accepted"
    return "needs_review"


def edit_matches(payload, target, field, desired):
    if payload.get("peerId") != target or payload.get("action") != RECEIPT_ACTIONS[field]:
        return False
    key = "on" if field in ("starred", "blocked") else field
    if key not in payload or (key == "labelIds" and not _valid_label_ids(payload[key])):
        return False
    return state_hash(field, payload[key]) == desired


def panel_key(scope, field, username):
    return "contacts:" + digest([scope, field, username])


async def check_panel_edit(ctx, field, target, *, request_version=None):
    # The Dashboard and private tools keep different journals. Check the other
    # writer under the adapter's shared mutation lock before claiming either one.
    adapter = ctx.adapter
    metadata = star_map.get(f"{__package__}.main")
    if not adapter.state.server_id:
        return
    if not metadata or not metadata.activated or not metadata.star_cls:
        raise ToolError("needs_review", "dashboard_unavailable")
    plugin = metadata.star_cls
    scope = digest(
        [
            adapter.meta().id,
            identity_hash(adapter.native_config),
            adapter.state.server_id,
            adapter.bot_self_id,
        ]
    )
    key = panel_key(scope, field, target)
    if field in LABEL_METHODS:
        intent = (await plugin.get_kv_data("contact-labels:" + scope, {})).get(key, {})
    else:
        intent = await plugin.get_kv_data(key, {})
    if intent.get("status") in ("needs_review", "partial"):
        raise ToolError("needs_review", "pending_dashboard_edit")
    if (
        request_version
        and intent.get("status") == "accepted"
        and intent.get("signature") == digest(request_version)
    ):
        raise ToolError("already_submitted", "dashboard_request_accepted")


def tool_edit_pending(adapter, field, username, *, request_version=None):
    account = adapter.native_config.account_id
    if field in LABEL_METHODS:
        return any(
            row["action"] == field and row["target"] == username
            for row in adapter.state.pending_label_actions(account)
        )
    elif field in ("send_request", "accept_request"):
        target = _hash(username) if field == "accept_request" else username
        prior = adapter.state.friend_operation(field, target)
        if (
            prior
            and request_version
            and prior["revision_hash"] == _hash(request_version)
            and prior["status"] in ("submitted", "contact", "wecom_added", "wecom_added_pending")
        ):
            return True
    elif field == "labelIds":
        prior = adapter.state.recent_label_set(
            account, label_set_target(username), legacy_label_target(username)
        )
    else:
        target = _hash(account, adapter.bot_self_id, username)
        prior = adapter.state.friend_operation("contact_" + field, target)
    return prior and prior["status"] in ("pending", "submitting", "needs_review", "partial")


async def edit_friend(ctx, action, username, value):
    from .adapter import track_send_task
    from .group_panel import poll

    if not _opaque(username) or username.endswith("@chatroom"):
        raise ToolError("invalid_request")
    adapter = ctx.adapter
    store, writer = adapter.state, adapter.admin_client
    if not writer or writer.account_id != ctx.account:
        raise ToolError("configuration_error")
    async with (
        track_send_task(adapter),
        adapter.loop_guard.gate(ctx.thread),
        adapter.actions.label_set_lock,
    ):
        await writer.open()
        context(ctx.event, friends=True)
        row = await read_contact_for_labels(ctx, username)
        version = contact_label_version(row)
        changes = contact_change(row, action, value)
        if "labelIds" in changes:
            if row.get("privacyPending") or row.get("remarkPending"):
                raise ToolError("needs_review")
            return await adapter.actions.set_contact_labels(
                ctx,
                label_set_target(username),
                {"username": username, "label_ids": changes["labelIds"]},
                retry_unconfirmed=False,
                item=row,
            )
        field = next(iter(changes))
        await check_panel_edit(ctx, field, username)
        operation = "contact_" + field
        target = _hash(ctx.account, adapter.bot_self_id, username)
        desired = state_hash(field, changes[field])
        revision = desired + ":" + _hash(ctx.thread, ctx.message_id, action, value)
        prior = store.friend_operation(operation, target)
        pending = prior and prior["status"] in ("submitting", "needs_review", "partial")
        context(ctx.event, friends=True)
        if row.get("privacyPending") or row.get("remarkPending"):
            raise ToolError("needs_review")
        if pending:
            expected = prior["revision_hash"].split(":")[0]
            if (
                not prior["operation_id"]
                and not prior["key"].startswith("legacy-")
                and current_hash(row, field) == expected
            ):
                store.finish_friend_operation(prior["key"], "success")
                pending = False
                if expected == desired:
                    return result(action, "success")
        if not pending:
            if prior and prior["status"] == "success" and prior["revision_hash"] == revision:
                return result(action, "success")
            if matches(row, changes):
                return result(action, "success", message="当前联系人资料已符合要求。")
            keyed = adapter.actions.label_sets_use_key()
            key = ("legacy-" if keyed else "") + secrets.token_hex(24)
            if not store.start_friend_operation(
                operation, target, revision, key, prior["key"] if prior else None
            ):
                return result(action, "needs_review")
            expected = desired
        else:
            key = prior["key"]
        try:
            if pending:
                if prior["operation_id"]:
                    op = await writer.operation(prior["operation_id"])
                    if op.get("id") != prior["operation_id"]:
                        return result(action, "needs_review")
                elif key.startswith("legacy-"):
                    op = await writer.contact_mutation_by_key(key)
                else:
                    return result(action, "needs_review")
            else:
                try:
                    op = await writer.patch_contact(
                        username, changes, version, key if keyed else None
                    )
                except NativeAPIError as exc:
                    if rejected(exc):
                        store.finish_friend_operation(key, "failed")
                        return result(action, "failed")
                    if not keyed:
                        raise
                    op = await writer.contact_mutation_by_key(key)
            if (
                not _opaque(op.get("id"))
                or op.get("accountId") != ctx.account
                or op.get("kind") != "contact_mutation"
            ):
                return result(action, "needs_review")
            store.finish_friend_operation(key, "needs_review", op["id"])
            op = await poll(writer, op, "contact_mutation")
        except NativeAPIError:
            store.finish_friend_operation(key, "needs_review")
            return result(action, "needs_review")
        payload = op.get("result")
        if (
            not isinstance(payload, dict)
            or payload.get("action") != RECEIPT_ACTIONS[field]
            or payload.get("peerId", username) != username
        ):
            return result(action, "needs_review")
        status = receipt_status(op)
        if status == "accepted":
            if not edit_matches(payload, username, field, expected):
                return result(action, "needs_review")
            store.finish_friend_operation(key, "success")
            if expected != desired:
                return result(
                    action, "needs_review", message="上次变更已受理，请同步资料后再确认本次修改。"
                )
            return result(action, "success", message="已受理，请等待微信同步资料。")
        store.finish_friend_operation(key, status)
        return result(action, status)
