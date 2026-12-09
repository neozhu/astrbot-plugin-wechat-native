"""Current-chat music cards and an opt-in Apple song catalog."""

import hashlib
import json
import re
import time
import unicodedata
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp

from .event import has_real_mention
from .native_client import NativeAPIError, SendError
from .tool_support import ToolError, context, error_result, result

SEARCH_MUSIC = "wechat_search_music"
SEND_MUSIC = "wechat_send_music_card"
MUSIC_TOOLS = {SEARCH_MUSIC, SEND_MUSIC}
MIN_NATIVE_VERSION = (4, 2, 0)
APPLE_SEARCH_URL = "https://itunes.apple.com/search"
APPLE_TRACK_HOSTS = {"music.apple.com", "itunes.apple.com"}
MAX_CANDIDATES = 8
CANDIDATE_TTL_SECONDS = 120
MAX_SESSIONS = 128
URL_IN_TEXT = re.compile(r"https?://[^\s<>「」《》\"']+")
POINT_SONG = re.compile(
    r"(?:请\s*)?(?:给我)?点(?:一首)?(?:(?P<artist>[^《》\r\n，。！？,!?]{1,64})的)?"
    r"《(?P<title>[^《》\r\n]{1,100})》[！。!]*"
)
POINT_PLAIN = re.compile(r"点歌[ \t]+(?P<title>[^《》\r\n，。！？,!?]{1,100})")
SELECT_SONG = re.compile(r"选第([1-8])首[。！!]*")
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


def music_context(event, *, search=False):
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
        or search
        and not cfg.enable_music_search
    ):
        raise ToolError("not_available", "music_disabled")
    version = getattr(adapter.client, "native_version", None)
    if version is not None and version < MIN_NATIVE_VERSION:
        raise ToolError("unsupported_version", "music_version")
    return ctx


async def _search_apple(country, query, artist):
    params = {
        "country": country,
        "media": "music",
        "entity": "song",
        "limit": str(MAX_CANDIDATES),
        "term": " ".join(part for part in (query, artist) if part),
    }
    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=8),
                trust_env=True,
                auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                headers={"Accept-Encoding": "identity"},
            ) as session,
            session.get(APPLE_SEARCH_URL, params=params, allow_redirects=False) as response,
        ):
            if response.status != 200:
                raise ValueError
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                if len(body) + len(chunk) > 1024 * 1024:
                    raise ValueError
                body.extend(chunk)
            rows = json.loads(body)["results"]
            if not isinstance(rows, list) or len(rows) > MAX_CANDIDATES:
                raise ValueError
            return rows
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError, TypeError, KeyError) as error:
        raise ToolError("not_available", "music_catalog_unavailable") from error


def _candidate(row):
    if not isinstance(row, dict) or row.get("kind") != "song":
        return None
    try:
        title = _text(row.get("trackName"), 300)
        singer = _text(row.get("artistName"), 240)
        album = _text(row.get("collectionName") or "", 300)
        url = _song_url(row.get("trackViewUrl"))
    except ToolError:
        return None
    parsed = urlsplit(url)
    if (
        not title
        or not singer
        or parsed.scheme != "https"
        or parsed.hostname not in APPLE_TRACK_HOSTS
    ):
        return None
    return {"title": title, "singer": singer, "album": album, "url": url}


def _normalized(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


class MusicCards:
    def __init__(self, adapter):
        self.adapter = adapter
        self.candidates = {}
        self.generation = 0

    def clear(self):
        self.candidates.clear()
        self.generation += 1

    def _selection(self, ctx, selection_id):
        scope = (ctx.account, ctx.thread, ctx.sender)
        expires, options = self.candidates.get(scope, (0, {}))
        if expires <= time.monotonic():
            self.candidates.pop(scope, None)
            raise ToolError("invalid_request", "music_selection_expired")
        if type(selection_id) is int and 1 <= selection_id <= len(options):
            return list(options.values())[selection_id - 1]
        if isinstance(selection_id, str) and selection_id in options:
            return options[selection_id]
        raise ToolError("invalid_request", "music_selection_expired")

    async def search(self, ctx, query, artist):
        query, artist = _text(query, 300), _text(artist, 240)
        if not query:
            raise ToolError("invalid_request")
        country = self.adapter.native_config.music_search_country
        scope = (ctx.account, ctx.thread, ctx.sender)
        self.candidates.pop(scope, None)
        generation = self.generation
        rows = await _search_apple(country, query, artist)
        music_context(ctx.event, search=True)
        if generation != self.generation:
            raise ToolError("not_available", "music_selection_expired")
        by_url = {song["url"]: song for row in rows if (song := _candidate(row)) is not None}
        options = {uuid4().hex: song for song in by_url.values()}
        if len(self.candidates) >= MAX_SESSIONS:
            self.candidates.pop(next(iter(self.candidates)))
        if options:
            self.candidates[scope] = (time.monotonic() + CANDIDATE_TTL_SECONDS, options)
        items = []
        for selection_id, song in options.items():
            items.append(
                {
                    "selectionId": selection_id,
                    "title": song["title"],
                    "singer": song["singer"],
                    "album": song["album"],
                    "exactMatch": _normalized(song["title"]) == _normalized(query)
                    and (not artist or _normalized(song["singer"]) == _normalized(artist)),
                },
            )
        return result(
            SEARCH_MUSIC,
            "success",
            items=items,
            count=len(items),
            message="已找到歌曲。" if items else "曲库里没有匹配歌曲，可以提供歌曲页面链接。",
        )

    async def send(self, ctx, selection_id="", url="", title="", singer=""):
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
                if selection_id != "":
                    if url or title or singer:
                        raise ToolError("invalid_request")
                    selected = self._selection(ctx, selection_id)
                    card = {field: selected[field] for field in ("url", "title", "singer", "album")}
                else:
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


async def music_result(event, action, **args):
    from .adapter import track_send_task

    try:
        ctx = music_context(event, search=action == SEARCH_MUSIC)
        async with track_send_task(ctx.adapter):
            if action == SEARCH_MUSIC:
                return await ctx.adapter.music_cards.search(ctx, **args)
            return await ctx.adapter.music_cards.send(ctx, **args)
    except Exception as error:
        value = error_result(action, error)
        messages = {
            "music_version": "发送音乐卡片需要 Native v4.2.0 或更高版本。",
            "music_catalog_unavailable": "暂时无法访问曲库，可以提供歌曲页面链接。",
            "music_selection_expired": "歌曲候选已失效，请重新点歌。",
            "music_url_required": "请在当前消息中提供歌曲页面链接和歌名。",
        }
        if isinstance(error, ToolError) and error.reason in messages:
            value["message"] = messages[error.reason]
        return value


async def direct_music_request(event, *, can_search):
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
        return await music_result(
            event, SEND_MUSIC, title=share["title"], url=share["url"].rstrip("，。！？")
        )
    if not can_search:
        return None
    if choice := SELECT_SONG.fullmatch(text):
        return await music_result(event, SEND_MUSIC, selection_id=int(choice[1]))
    match = POINT_SONG.fullmatch(text) or POINT_PLAIN.fullmatch(text)
    if not match:
        return None
    search = await music_result(
        event, SEARCH_MUSIC, query=match["title"], artist=match.groupdict().get("artist") or ""
    )
    items = search.get("items")
    if not items:
        return search
    exact = [item for item in items if item["exactMatch"]]
    if len(exact) == 1:
        return await music_result(event, SEND_MUSIC, selection_id=exact[0]["selectionId"])
    choices = [
        f"{i}. {item['title']} · {item['singer']}"
        + (f"（{item['album']}）" if item["album"] else "")
        for i, item in enumerate(items, 1)
    ]
    return {**search, "message": "请回复「选第几首」，例如「选第1首」。\n" + "\n".join(choices)}
