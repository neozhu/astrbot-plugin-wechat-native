"""Current-chat contact cards and safe Native tool results."""

import re
import time
from dataclasses import dataclass

from .event import has_real_mention
from .friend_requests import _hash, _opaque, _text, supports_wecom, wecom_id
from .native_client import NativeAPIError, SendError
from .tool_support import ToolError, context, encode, error_result, result

READ_CARD = "wechat_read_contact_card"
SEND_CARD = "wechat_send_contact_card"
ADD_FROM_CARD = "wechat_add_friend_from_card"
CARD_TOOLS = {READ_CARD, SEND_CARD, ADD_FROM_CARD}
CARD_TYPES = (42, 66, 67)
CARD_KINDS = {"personal", "official_account", "wecom", "customer_support", "photo_account"}
SHAREABLE_ID = re.compile(r"(?:wxid|gh)_[a-zA-Z0-9_-]{1,250}")
SELF_CARD_REQUEST = re.compile(
    r"(?:请)?(?:(?:给我)?(?:发送|发)(?:一下|一张)?(?:你自己的|你的)(?:微信)?名片(?:给我)?"
    r"|把(?:你自己的|你的)(?:微信)?名片(?:发送|发)(?:一下)?给我)[，。！？,.!?]*"
)
MENTIONED_SELF_CARD_REQUEST = re.compile(
    rf"(?:@[^@\s]+[^\S\r\n]+)*{SELF_CARD_REQUEST.pattern}(?:[^\S\r\n]+@[^@\s]+)*"
)
MAX_RECENT_CARDS = 512


def is_self_card_request(event):
    raw = event.message_obj.raw_message
    if not isinstance(raw, dict) or raw.get("type") != 1:
        return False
    text = event.message_str.strip()
    prefix = event.get_extra("_consumed_provider_prefix")
    if isinstance(prefix, str) and prefix:
        text = text.removeprefix(prefix).lstrip()
    # A real @ may survive the adapter's standard mention formatting cleanup.
    if not event.is_private_chat() and has_real_mention(raw):
        return MENTIONED_SELF_CARD_REQUEST.fullmatch(text) is not None
    return SELF_CARD_REQUEST.fullmatch(text) is not None


def card_summary(raw):
    summary = raw.get("summary")
    if (
        raw.get("type") in CARD_TYPES
        and isinstance(summary, dict)
        and summary.get("kind") == "contact_card"
        and isinstance(summary.get("cardKind"), str)
        and summary["cardKind"] in CARD_KINDS
    ):
        return summary
    return None


def safe_summary(summary):
    fields = {"cardKind": summary["cardKind"]}
    # Only documented display fields enter the model or the recent-card cache.
    private = tuple(
        value
        for key in ("recipientRef", "antispamTicket", "ticket")
        if isinstance(value := summary.get(key), str) and value
    )
    for name in (
        "nickname",
        "username",
        "alias",
        "region",
        "contactId",
        "organization",
        "certInfo",
    ):
        value = _text(summary.get(name), 256)
        if (
            value
            and "<" not in value
            and ">" not in value
            and not value.endswith("@stranger")
            and not any(secret in value for secret in private)
        ):
            fields[name] = value
    for name in ("verified", "isSelf", "avatarAvailable"):
        if type(summary.get(name)) is bool:
            fields[name] = summary[name]
    return fields


def relationship(summary):
    if summary.get("isSelf") is True:
        return "self"
    if _opaque(summary.get("contactId")):
        return "friend"
    if _opaque(summary.get("recipientRef"), 8192):
        return "non_contact"
    return "unknown"


def card_context(event, *, add=False):
    ctx = context(event, send=True, friends=add)
    adapter = ctx.adapter
    if (
        not adapter.native_config.enable_contact_cards
        or getattr(adapter, "contact_cards", None) is None
    ):
        raise ToolError("not_available", "contact_cards_disabled")
    if adapter._events.get(ctx.message_id) is not event or adapter.client.account_id != ctx.account:
        raise ToolError("permission_denied")
    if ctx.thread.endswith("@im.chatroom"):
        raise ToolError("permission_denied")
    if add and (adapter.admin_client is None or adapter.admin_client.account_id != ctx.account):
        raise ToolError("configuration_error")
    if adapter.contact_cards.unsupported:
        raise ToolError("unsupported_version")
    return ctx


@dataclass(frozen=True)
class CardSource:
    message_id: str
    server_id: str
    sender: str = ""
    message_type: int | None = None


class ContactCards:
    def __init__(self, adapter):
        self.adapter = adapter
        self.unsupported = False
        self.recent = {}
        self.incomplete_until = 0.0
        self.generation = 0

    def clear(self):
        self.recent.clear()
        self.incomplete_until = 0.0
        self.generation += 1

    def set_native_version(self, status):
        identity = status.get("version")
        version = identity.get("version") if isinstance(identity, dict) else identity
        if isinstance(version, str):
            match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+].+)?", version)
            if match:
                self.unsupported = tuple(map(int, match.groups())) < (3, 9, 0)

    @property
    def ttl(self):
        return self.adapter.native_config.contact_card_context_ttl_seconds

    def _prune(self, now):
        while self.recent:
            oldest = next(iter(self.recent))
            if self.recent[oldest][2] + self.ttl > now:
                break
            self.recent.pop(oldest)

    def remember(self, raw):
        now = time.monotonic()
        self._prune(now)
        if len(self.recent) >= MAX_RECENT_CARDS:
            _, _, evicted_at, _ = self.recent.pop(next(iter(self.recent)))
            self.incomplete_until = evicted_at + self.ttl
        source = CardSource(raw["id"], raw["serverId"], raw["senderId"], raw["type"])
        self.recent[raw["id"]] = (raw["threadId"], source, now, safe_summary(raw["summary"]))

    def recall(self, thread, server_id):
        for message_id, (chat, source, _, _) in list(self.recent.items()):
            if chat == thread and source.server_id == server_id:
                self.recent.pop(message_id)

    def locate(self, ctx, message_id):
        store = self.adapter.state
        if message_id != "":
            if not _opaque(message_id, 1024):
                raise ToolError("invalid_request")
            server_id = store.contact_card_server_id(message_id, ctx.thread)
            if server_id is None:
                raise ToolError("card_not_found")
            cached = self.recent.get(message_id)
            return cached[1] if cached else CardSource(message_id, server_id)

        raw = ctx.event.message_obj.raw_message
        quote = raw.get("quote")
        if (
            raw.get("type") == 49
            and raw.get("appMessageType") == 57
            and isinstance(quote, dict)
            and quote.get("type") in CARD_TYPES
        ):
            server_id, sender = quote.get("serverId"), quote.get("senderId")
            if quote.get("state") == "recalled" or not _opaque(server_id) or not _opaque(sender):
                raise ToolError("card_not_found")
            original_id = store.find_message_id(ctx.thread, server_id)
            if (
                not original_id
                or store.contact_card_server_id(original_id, ctx.thread) != server_id
            ):
                raise ToolError("card_not_found")
            return CardSource(original_id, server_id, sender, quote["type"])

        now = time.monotonic()
        self._prune(now)
        candidates = [
            source
            for thread, source, _, _ in self.recent.values()
            if thread == ctx.thread
            and source.sender == ctx.sender
            and store.message_status(source.message_id) == "contact_card"
        ]
        if len(candidates) > 1 or now < self.incomplete_until:
            raise ToolError("ambiguous_card")
        if not candidates:
            raise ToolError("card_not_found")
        return candidates[0]

    async def load(self, ctx, source, *, add=False):
        generation = self.generation
        try:
            raw = await self.adapter.client.message(source.message_id)
        except NativeAPIError as error:
            if error.status == 404:
                raise ToolError("card_not_found") from None
            raise
        card_context(ctx.event, add=add)
        store = self.adapter.state
        sender = raw.get("senderId")
        cfg = self.adapter.native_config
        if (
            generation != self.generation
            or raw.get("id") != source.message_id
            or raw.get("accountId") != ctx.account
            or raw.get("threadId") != ctx.thread
            or raw.get("serverId") != source.server_id
            or not _opaque(sender)
            or (source.sender and sender != source.sender)
            or (source.message_type is not None and raw.get("type") != source.message_type)
            or raw.get("direction") != "incoming"
            or sender == self.adapter.bot_self_id
            or (
                ctx.event.is_private_chat()
                and cfg.allowed_users
                and sender not in cfg.allowed_users
            )
            or raw.get("recall") is not None
            or store.contact_card_server_id(source.message_id, ctx.thread) != source.server_id
            or (summary := card_summary(raw)) is None
        ):
            raise ToolError("card_not_found")
        return summary

    async def read(self, ctx, message_id):
        source = self.locate(ctx, message_id)
        summary = await self.load(ctx, source)
        fields = {"contactId": None, "isSelf": False, **safe_summary(summary)}
        relation = relationship(summary)
        return result(
            READ_CARD,
            "ok",
            messageId=source.message_id,
            relationship=relation,
            canAddFriend=relation == "non_contact" and (
                fields["cardKind"] == "personal"
                or (
                    fields["cardKind"] == "wecom"
                    and wecom_id(fields.get("username"))
                    and fields.get("username") == summary.get("username")
                    and supports_wecom(self.adapter.client)
                )
            ),
            **fields,
        )

    async def send(self, ctx, contact_id):
        from .adapter import track_send_task

        if not isinstance(contact_id, str) or (
            contact_id != "self" and SHAREABLE_ID.fullmatch(contact_id) is None
        ):
            raise ToolError("invalid_request")
        adapter = self.adapter
        async with (
            track_send_task(adapter),
            adapter.loop_guard.gate(ctx.thread),
            adapter._send_lock,
        ):
            card_context(ctx.event)
            if contact_id != "self" and ctx.event.is_admin() is not True:
                raise ToolError("permission_denied")
            key = "astrbot-card-" + _hash(
                ctx.account, adapter.meta().id, ctx.thread, ctx.message_id, contact_id
            )
            previous = adapter.state.send_record(key)
            if previous and previous["state"] in {"accepted", "failed"}:
                return result(SEND_CARD, previous["state"], sendId=previous["send_id"])
            if not previous:
                adapter.state.begin_send(key, ctx.message_id, ctx.thread)
            send_id = None
            try:
                if previous:
                    receipt = await adapter.client.send_by_key(key)
                    if (
                        receipt.get("accountId") != ctx.account
                        or receipt.get("destination") != ctx.thread
                        or not _opaque(receipt.get("id"))
                        or (previous["send_id"] and previous["send_id"] != receipt["id"])
                    ):
                        raise SendError("receipt_identity_mismatch", key)
                    send_id = receipt["id"]
                    status = {
                        "accepted": "accepted",
                        "failed": "failed",
                        "cancelled": "failed",
                    }.get(receipt.get("state"), "needs_review")
                else:
                    receipt = await adapter.client.send_contact_card(ctx.thread, contact_id, key)
                    send_id = receipt["id"]
                    status = "accepted"
            except SendError as error:
                status = "failed" if error.state in {"failed", "cancelled"} else "needs_review"
                send_id = error.send_id
            except NativeAPIError as error:
                if previous or error.status in {0, 408, 409, 429} or error.status >= 500:
                    status = "needs_review"
                else:
                    adapter.state.finish_send(key, "failed", None)
                    raise
            adapter.state.finish_send(key, status, send_id)
            return result(SEND_CARD, status, sendId=send_id)


async def card_result(event, action, **args):
    try:
        ctx = card_context(event, add=action == ADD_FROM_CARD)
        cards = ctx.adapter.contact_cards
        if action == SEND_CARD:
            return await cards.send(ctx, **args)
        if action == READ_CARD:
            return await cards.read(ctx, **args)
        return await ctx.adapter.friend_requests.send_from_card(ctx, **args)
    except Exception as error:
        return error_result(action, error)


async def run_card(event, action, **args):
    return encode(await card_result(event, action, **args))
