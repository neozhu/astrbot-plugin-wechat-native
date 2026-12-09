"""Send music cards from links provided in the current chat."""

import hashlib
import ipaddress
import json
import re
import unicodedata
from urllib.parse import urlsplit

from .event import has_real_mention
from .native_client import NativeAPIError, SendError
from .tool_support import ToolError, context, error_result, result

SEND_MUSIC = "wechat_send_music_card"
MIN_NATIVE_VERSION = (4, 2, 0)
URL_IN_TEXT = re.compile(r"https?://[^\s<>「」《》\"']+")
SHARE_SONG = re.compile(
    r"(?:请\s*)?把《(?P<title>[^《》\r\n]{1,100})》发成音乐卡片[：: \t]+(?P<url>https?://\S+)"
)
LEADING_MENTION = re.compile(r"^(?:@[^@\s]+[^\S\r\n]+)+")
TRAILING_MENTION = re.compile(r"(?:[^\S\r\n]+@[^@\s]+)+$")


def _text(value, limit):
    if (
        not isinstance(value, str)
        or len(value.encode("utf-8")) > limit
        or any(unicodedata.category(char) == "Cc" for char in value)
    ):
        raise ToolError("invalid_request")
    return value.strip()


def _song_url(value):
    value = _text(value, 4096)
    if any(char.isspace() for char in value):
        raise ToolError("invalid_request")
    try:
        url = urlsplit(value)
        valid = (
            url.scheme in {"http", "https"}
            and url.hostname
            and "@" not in url.netloc
            and url.port is None
            and url.hostname != "localhost"
        )
    except ValueError:
        valid = False
    if not valid:
        raise ToolError("invalid_request")
    return value


def _optional_url(value, *, public=False):
    """Return a usable card address, or None so an optional field is left out."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        value = _song_url(value)
        url = urlsplit(value)
    except (ToolError, ValueError):
        return None
    if url.fragment and public:
        return None
    if public:
        try:
            if not ipaddress.ip_address(url.hostname).is_global:
                return None
        except ValueError:
            pass
    return value


def music_component_card(component):
    """Build a Native `kind: music` body from an AstrBot Music component.

    Lets other plugins, such as song-request plugins, send a music card by
    putting a Music component in the reply chain.
    """
    url = _optional_url(component.url) or _optional_url(component.audio)
    title = component.title.strip() if isinstance(component.title, str) else ""
    if not url or not title:
        raise ValueError("音乐卡片需要歌名和 http(s) 歌曲链接")
    card = {"url": url, "title": title[:100]}
    if isinstance(component.content, str) and component.content.strip():
        card["singer"] = component.content.strip()[:80]
    if data_url := _optional_url(component.audio):
        card["dataUrl"] = data_url
    if cover_url := _optional_url(component.image, public=True):
        card["coverUrl"] = cover_url
    return card


def music_context(event):
    ctx = context(event, send=True)
    adapter = ctx.adapter
    cfg = adapter.native_config
    raw = event.message_obj.raw_message
    if (
        adapter._events.get(ctx.message_id) is not event
        or adapter.client.account_id != ctx.account
        or ctx.thread.endswith("@im.chatroom")
        or not (raw.get("type") == 1 or raw.get("type") == 49 and raw.get("appMessageType") == 57)
    ):
        raise ToolError("permission_denied")
    if (
        not getattr(cfg, "enable_music_cards", False)
        or getattr(adapter, "music_cards", None) is None
    ):
        raise ToolError("not_available", "music_disabled")
    version = getattr(adapter.client, "native_version", None)
    if version is not None and version < MIN_NATIVE_VERSION:
        raise ToolError("unsupported_version", "music_version")
    return ctx


class MusicCards:
    def __init__(self, adapter):
        self.adapter = adapter

    async def send(self, ctx, *, url, title, singer):
        adapter = self.adapter
        async with adapter.loop_guard.gate(ctx.thread), adapter._send_lock:
            music_context(ctx.event)
            key = (
                "astrbot-music-"
                + hashlib.sha256(
                    json.dumps(
                        (
                            ctx.account,
                            adapter.meta().id,
                            ctx.thread,
                            ctx.message_id,
                            adapter.bot_self_id,
                        )
                    ).encode()
                ).hexdigest()
            )
            store = adapter.state
            previous = store.send_record(key)
            if previous and previous["state"] in {"accepted", "failed"}:
                return self._send_result(previous["state"], replayed=True)

            if not previous:
                url, title, singer = _song_url(url), _text(title, 300), _text(singer, 240)
                raw = ctx.event.message_obj.raw_message
                body = raw.get("body")
                supplied = URL_IN_TEXT.findall(body) if isinstance(body, str) else []
                if not title or not any(
                    url in (value, value.rstrip("，。！？,!.")) for value in supplied
                ):
                    raise ToolError("invalid_request", "music_url_required")
                card = {"url": url, "title": title}
                if singer:
                    card["singer"] = singer
                store.begin_send(key, ctx.message_id, ctx.thread)
            send_id = previous["send_id"] if previous else None
            try:
                receipt = (
                    await adapter.client.send_intent_receipt(ctx.thread, key, send_id)
                    if previous
                    else await adapter.client.send_music_card(ctx.thread, card, key)
                )
            except SendError as error:
                status = "failed" if error.state in {"failed", "cancelled"} else "needs_review"
                store.finish_send(key, status, error.send_id)
                return self._send_result(status)
            except NativeAPIError as error:
                if previous or error.status == 409:
                    store.finish_send(key, "needs_review", send_id)
                    return self._send_result("needs_review")
                store.finish_send(key, "failed")
                raise
            store.finish_send(key, "accepted", receipt["id"])
            store.mark_message(ctx.message_id, "replied")
            adapter.loop_guard.outgoing(ctx.thread, key, "", trigger=ctx.message_id)
            return self._send_result("accepted")

    @staticmethod
    def _send_result(status, *, replayed=False):
        fields = {}
        if status == "accepted":
            fields["message"] = (
                "已返回这条请求原有的音乐卡片回执。" if replayed else "微信已受理音乐卡片发送。"
            )
        return result(SEND_MUSIC, status, **fields)


async def music_result(event, *, url, title, singer=""):
    from .adapter import track_send_task

    try:
        ctx = music_context(event)
        async with track_send_task(ctx.adapter):
            return await ctx.adapter.music_cards.send(ctx, url=url, title=title, singer=singer)
    except Exception as error:
        value = error_result(SEND_MUSIC, error)
        messages = {
            "music_version": "发送音乐卡片需要 Native v4.2.0 或更高版本。",
            "music_url_required": "请在当前消息中提供歌曲页面链接和歌名。",
        }
        if isinstance(error, ToolError) and error.reason in messages:
            value["message"] = messages[error.reason]
        return value


async def direct_music_request(event):
    raw = event.message_obj.raw_message
    if not isinstance(raw, dict) or raw.get("type") != 1:
        return None
    text = event.message_str.strip()
    if len(text) > 4400:
        return None
    prefix = event.get_extra("_consumed_provider_prefix")
    if isinstance(prefix, str) and prefix:
        text = text.removeprefix(prefix).lstrip()
    if not event.is_private_chat() and has_real_mention(raw):
        text = LEADING_MENTION.sub("", text)
        text = TRAILING_MENTION.sub("", text)
    if share := SHARE_SONG.fullmatch(text):
        return await music_result(event, title=share["title"], url=share["url"].rstrip("，。！？"))
    return None
