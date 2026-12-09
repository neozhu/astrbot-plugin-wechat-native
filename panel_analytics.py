"""Read-only panel analytics: AstrBot token usage and non-blocking chat name resolution."""

import asyncio
import time
from calendar import monthrange
from collections import OrderedDict, defaultdict
from datetime import UTC, datetime, timedelta
from datetime import time as dt_time
from urllib.parse import unquote

from astrbot.api import logger
from astrbot.core.db.chat_usage import chat_usage
from sqlmodel import select

from .config import PLUGIN_ID
from .connection_probe import identity_hash
from .event import session_id, session_target
from .native_client import NativeAPIError, NativeClient

_MAX_RESOLVED_THREADS = 15
_MAX_NATIVE_GROUPS = 10
_MAX_NATIVE_CONTACT_PAGES = 2


def clean_name(value: object, limit: int = 60) -> str:
    """Normalize a display name while stripping control characters."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(" " if ord(c) < 32 or 127 <= ord(c) <= 159 else c for c in value)
    return " ".join(cleaned.split())[:limit]


def short_thread_id(thread: str) -> str:
    """Return a masked or shortened identifier safe for UI display."""
    if not isinstance(thread, str) or not thread:
        return "—"
    if thread.endswith("@chatroom"):
        stem = thread[: -len("@chatroom")]
        if len(stem) > 6:
            return f"{stem[:6]}…@chatroom"
        return thread
    if len(thread) > 14:
        return f"{thread[:6]}…{thread[-4:]}"
    return thread


def parse_bot_umo(umo: object, bot_id: str, account_id: str) -> tuple[str, str, str | None] | None:
    """Validate and extract (thread, kind, optional_group_sender) for one bot+account."""
    if not isinstance(umo, str) or not umo:
        return None
    parts = umo.split(":", 2)
    if len(parts) != 3 or parts[0] != bot_id:
        return None
    session_part = parts[2]
    try:
        thread = session_target(session_part, account_id)
    except ValueError:
        return None
    session_parts = session_part.split("|")
    sender = unquote(session_parts[3]) if len(session_parts) == 4 and session_parts[3] else None
    kind = "group" if thread.endswith("@chatroom") else "private"
    return thread, kind, sender


def _ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _plugin_labels(context) -> dict[str, str]:
    labels: dict[str, str] = {}
    getter = getattr(context, "get_all_stars", None)
    if not callable(getter):
        return labels
    try:
        stars = getter() or []
    except Exception:
        return labels
    for star in stars:
        label = clean_name(getattr(star, "display_name", None) or getattr(star, "name", None), 48)
        if not label:
            continue
        for key in (getattr(star, "plugin_id", None), getattr(star, "name", None)):
            if isinstance(key, str) and key:
                labels[key] = label
    return labels


def _resolve_plugin_identity(plugin_id: object, labels: dict[str, str]) -> tuple[str, str]:
    if not isinstance(plugin_id, str) or not plugin_id.strip():
        return "__agent__", "主对话 Agent"
    pid = plugin_id.strip()
    if pid == PLUGIN_ID or pid.endswith(f"/{PLUGIN_ID}"):
        return PLUGIN_ID, "WeChat Native 内置能力"
    return pid, labels.get(pid) or clean_name(pid, 48)


async def read_token_usage(
    context,
    bot_id: str,
    account_id: str,
    *,
    range_days: int = 7,
    now: datetime | None = None,
) -> dict:
    """Aggregate read-only LLM token & plugin usage from AstrBot's chat_usage ledger."""
    range_days = range_days if range_days in range(1, 32) else 7
    unavailable = {
        "available": False,
        "range_days": range_days,
        "total_tokens": 0,
        "input_other": 0,
        "input_cached": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "calls": 0,
        "unknown_usage_calls": 0,
        "cache_hit_rate": None,
        "by_scene": {
            "group": {"tokens": 0, "calls": 0},
            "private": {"tokens": 0, "calls": 0},
        },
        "by_plugin": [],
        "by_thread": {},
        "daily_tokens": {},
        "month_token_dates": [],
        "monthly_tokens_by_thread": {},
    }
    db = getattr(context, "_db", None)
    if db is None or not hasattr(db, "get_db"):
        return unavailable

    today = (now or datetime.now().astimezone()).date()
    range_start = today - timedelta(days=range_days - 1)
    seven_day_start = today - timedelta(days=6)
    month_start = today.replace(day=1)
    query_start = datetime.combine(min(range_start, seven_day_start, month_start), dt_time.min)
    query_end = datetime.combine(today + timedelta(days=1), dt_time.min)
    # Naive midnights use the server's offset at each boundary, including DST changes.
    query_start_utc = query_start.astimezone(UTC).replace(tzinfo=None)
    query_end_utc = query_end.astimezone(UTC).replace(tzinfo=None)

    try:
        async with db.get_db() as session:
            result = await session.execute(
                select(chat_usage).where(
                    chat_usage.c.created_at >= query_start_utc,
                    chat_usage.c.created_at < query_end_utc,
                    chat_usage.c.umo.startswith(f"{bot_id}:", autoescape=True),
                )
            )
            records = result.all()
    except Exception as error:
        logger.debug("WeChat Native 面板 Token 统计跳过：type=%s", type(error).__name__)
        return unavailable

    labels = _plugin_labels(context)
    input_other = 0
    input_cached = 0
    output_tokens = 0
    calls = 0
    unknown_usage_calls = 0
    by_scene = {"group": {"tokens": 0, "calls": 0}, "private": {"tokens": 0, "calls": 0}}
    by_plugin: dict[str, dict] = {}
    by_thread: dict[str, dict] = {}
    daily_tokens: dict[str, dict[str, int]] = defaultdict(lambda: {"tokens": 0, "calls": 0})
    monthly_tokens_by_thread: dict[str, dict[str, int]] = {}

    for record in records:
        parsed = parse_bot_umo(record.umo, bot_id, account_id)
        if parsed is None:
            continue
        thread, kind, sender = parsed
        created_utc = _ensure_aware_utc(record.created_at)
        created_day = created_utc.astimezone().date()
        cached = record.token_input_cached or 0
        other = record.token_input_other or 0
        output = record.token_output or 0
        total = other + cached + output

        day_key = created_day.isoformat()
        if created_day >= seven_day_start:
            daily_tokens[day_key]["tokens"] += total
            daily_tokens[day_key]["calls"] += 1
        if created_day >= month_start:
            thread_days = monthly_tokens_by_thread.setdefault(thread, {})
            thread_days[day_key] = thread_days.get(day_key, 0) + total

        if created_day < range_start:
            continue

        input_other += other
        input_cached += cached
        output_tokens += output
        calls += 1
        if getattr(record, "is_request", True) and record.token_input_other is None:
            unknown_usage_calls += 1

        by_scene[kind]["tokens"] += total
        by_scene[kind]["calls"] += 1

        pid, plabel = _resolve_plugin_identity(record.plugin_id, labels)
        pentry = by_plugin.setdefault(
            pid,
            {
                "plugin_id": pid,
                "label": plabel,
                "tokens": 0,
                "calls": 0,
                "group_tokens": 0,
                "private_tokens": 0,
                "group_calls": 0,
                "private_calls": 0,
            },
        )
        pentry["tokens"] += total
        pentry["calls"] += 1
        pentry[f"{kind}_tokens"] += total
        pentry[f"{kind}_calls"] += 1

        ts = created_utc.timestamp()
        tentry = by_thread.setdefault(
            thread,
            {
                "kind": kind,
                "tokens": 0,
                "calls": 0,
                "last_active_at": ts,
                "last_active_day": day_key,
                "sessions": {},
            },
        )
        tentry["tokens"] += total
        tentry["calls"] += 1
        if ts > tentry["last_active_at"]:
            tentry["last_active_at"] = ts
            tentry["last_active_day"] = day_key

        if kind == "group" and sender:
            sentry = tentry["sessions"].setdefault(
                record.umo,
                {
                    "umo": record.umo,
                    "sender": sender,
                    "tokens": 0,
                    "calls": 0,
                    "last_active_at": ts,
                },
            )
            sentry["tokens"] += total
            sentry["calls"] += 1
            if ts > sentry["last_active_at"]:
                sentry["last_active_at"] = ts

    input_tokens = input_other + input_cached
    total_tokens = input_tokens + output_tokens
    sorted_plugins = sorted(
        by_plugin.values(),
        key=lambda item: (-item["tokens"], -item["calls"], item["plugin_id"]),
    )[:12]

    return {
        "available": True,
        "range_days": range_days,
        "total_tokens": total_tokens,
        "input_other": input_other,
        "input_cached": input_cached,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "calls": calls,
        "unknown_usage_calls": unknown_usage_calls,
        "cache_hit_rate": (input_cached / input_tokens) if input_tokens > 0 else None,
        "by_scene": by_scene,
        "by_plugin": sorted_plugins,
        "by_thread": by_thread,
        "daily_tokens": dict(daily_tokens),
        "month_token_dates": [
            today.replace(day=day).isoformat()
            for day in range(1, monthrange(today.year, today.month)[1] + 1)
        ],
        "monthly_tokens_by_thread": monthly_tokens_by_thread,
    }


class ThreadNameCache:
    """Bounded in-memory TTL cache for read-only Native group/contact names."""

    def __init__(self, ttl: float = 300.0, miss_ttl: float = 60.0, max_entries: int = 500):
        self.ttl = ttl
        self.miss_ttl = miss_ttl
        self.max_entries = max_entries
        self._entries: OrderedDict[tuple[str, str], tuple[float, str]] = OrderedDict()

    def get(self, scope: str, key: str) -> tuple[bool, str]:
        cache_key = (scope, key)
        entry = self._entries.get(cache_key)
        if entry is None:
            return False, ""
        expires_at, name = entry
        if time.monotonic() >= expires_at:
            self._entries.pop(cache_key, None)
            return False, ""
        self._entries.move_to_end(cache_key)
        return True, name

    def set(self, scope: str, key: str, name: str) -> None:
        cache_key = (scope, key)
        ttl = self.ttl if name else self.miss_ttl
        self._entries[cache_key] = (time.monotonic() + ttl, name)
        self._entries.move_to_end(cache_key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)


def _extract_alias_name(alias, *, raw_candidates: set[str]) -> str:
    for attr in ("user_alias", "auto_name"):
        name = clean_name(getattr(alias, attr, None))
        if name and name not in raw_candidates:
            return name
    return ""


async def _fetch_native_group_name(client: NativeClient, account_id: str, thread: str, sem) -> str:
    async with sem:
        data = await client.group(thread)
    if data.get("roomId") != thread or data.get("accountId", account_id) != account_id:
        return ""
    return clean_name(data.get("displayName") or data.get("name"))


async def _fetch_native_contact_names(
    client: NativeClient, account_id: str, targets: set[str]
) -> dict[str, str]:
    found: dict[str, str] = {}
    cursor = ""
    seen_cursors: set[str] = set()
    for _ in range(_MAX_NATIVE_CONTACT_PAGES):
        page = await client.contacts(limit=50, relation="all", cursor=cursor)
        items = page.get("items")
        if not isinstance(items, list):
            break
        for item in items:
            if not isinstance(item, dict) or item.get("deleted") is True:
                continue
            if item.get("accountId", account_id) != account_id:
                continue
            username = item.get("username")
            if isinstance(username, str) and username in targets:
                name = clean_name(item.get("displayName") or item.get("alias"))
                if name:
                    found[username] = name
        if targets <= set(found):
            break
        next_cursor = page.get("nextCursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return found


async def resolve_thread_names(
    context,
    config,
    bot_id: str,
    threads: list[str],
    sub_umos: list[str],
    cache: ThreadNameCache | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Resolve display names via UmoAlias -> read-only Native cache -> fallback."""
    if not threads and not sub_umos:
        return {}, {}

    thread_names: dict[str, str] = {}
    umo_names: dict[str, str] = {}

    # Tier 1: AstrBot UmoAlias table (local DB, fast & user-editable).
    db = getattr(context, "_db", None)
    if db is not None and hasattr(db, "get_umo_aliases"):
        umo_to_thread: dict[str, str] = {}
        raw_by_umo: dict[str, set[str]] = {}
        for thread in threads:
            msg_type = "GroupMessage" if thread.endswith("@chatroom") else "FriendMessage"
            umo = f"{bot_id}:{msg_type}:{session_id(config.account_id, thread)}"
            umo_to_thread[umo] = thread
            raw_by_umo[umo] = {umo, thread}
        for sub_umo in sub_umos:
            parsed = parse_bot_umo(sub_umo, bot_id, config.account_id)
            raw_set = {sub_umo}
            if parsed:
                raw_set.add(parsed[0])
                if parsed[2]:
                    raw_set.add(parsed[2])
            raw_by_umo[sub_umo] = raw_set

        candidates = list(dict.fromkeys([*umo_to_thread, *sub_umos]))
        if candidates:
            try:
                aliases = await db.get_umo_aliases(candidates)
                for alias in aliases:
                    umo = getattr(alias, "umo", "")
                    name = _extract_alias_name(
                        alias, raw_candidates=raw_by_umo.get(umo, {umo})
                    )
                    if not name:
                        continue
                    if umo in umo_to_thread:
                        thread_names[umo_to_thread[umo]] = name
                    if umo in sub_umos:
                        umo_names[umo] = name
            except Exception as error:
                logger.debug("WeChat Native 面板读取会话别名跳过：type=%s", type(error).__name__)

    # Tier 2: Bounded read-only Native lookup for unresolved active threads.
    unresolved = [t for t in threads[:_MAX_RESOLVED_THREADS] if t not in thread_names]
    if not unresolved:
        return thread_names, umo_names

    scope = identity_hash(config)
    still_missing: list[str] = []
    for thread in unresolved:
        if cache is not None:
            hit, cached_name = cache.get(scope, thread)
            if hit:
                if cached_name:
                    thread_names[thread] = cached_name
                continue
        still_missing.append(thread)

    if not still_missing:
        return thread_names, umo_names

    try:
        token = await asyncio.to_thread(config.load_token)
    except ValueError:
        return thread_names, umo_names

    missing_groups = [t for t in still_missing if t.endswith("@chatroom")][:_MAX_NATIVE_GROUPS]
    missing_privates = {t for t in still_missing if not t.endswith("@chatroom")}
    try:
        async with asyncio.timeout(1.5):
            async with NativeClient(
                config.api_url, config.account_id, token, request_timeout=1.5
            ) as client:
                sem = asyncio.Semaphore(4)
                group_tasks = [
                    _fetch_native_group_name(client, config.account_id, thread, sem)
                    for thread in missing_groups
                ]
                contact_task = (
                    _fetch_native_contact_names(client, config.account_id, missing_privates)
                    if missing_privates
                    else None
                )
                results = await asyncio.gather(
                    *group_tasks,
                    *([] if contact_task is None else [contact_task]),
                    return_exceptions=True,
                )
                for thread, res in zip(missing_groups, results[: len(missing_groups)]):
                    name = res if isinstance(res, str) else ""
                    if name:
                        thread_names[thread] = name
                    if cache is not None:
                        cache.set(scope, thread, name)
                if contact_task is not None:
                    contact_res = results[-1]
                    resolved_contacts = contact_res if isinstance(contact_res, dict) else {}
                    for thread in missing_privates:
                        name = resolved_contacts.get(thread, "")
                        if name:
                            thread_names[thread] = name
                        if cache is not None:
                            cache.set(scope, thread, name)
    except (NativeAPIError, TimeoutError, OSError, ValueError):
        if cache is not None:
            for thread in [*missing_groups, *missing_privates]:
                cache.set(scope, thread, "")

    return thread_names, umo_names


def merge_panel_data(
    journal_stats: dict,
    token_stats: dict,
    config,
    thread_names: dict[str, str],
    umo_names: dict[str, str],
) -> tuple[dict, dict]:
    """Combine journal stats, token stats, and safe display names into the panel response."""
    tokens_public = {
        key: token_stats[key]
        for key in (
            "available",
            "range_days",
            "total_tokens",
            "input_other",
            "input_cached",
            "input_tokens",
            "output_tokens",
            "calls",
            "unknown_usage_calls",
            "cache_hit_rate",
            "by_scene",
            "by_plugin",
        )
    }
    if journal_stats.get("available") is not True:
        return journal_stats, tokens_public

    tok_by_thread = token_stats.get("by_thread") or {}
    daily_tokens = token_stats.get("daily_tokens") or {}
    monthly_tokens_by_thread = token_stats["monthly_tokens_by_thread"]
    tok_available = bool(token_stats.get("available"))

    enriched_split = []
    for entry in journal_stats.get("daily_split", []):
        day = entry["date"]
        tok_day = daily_tokens.get(day, {})
        enriched_split.append(
            {
                **entry,
                "tokens": tok_day.get("tokens", 0) if tok_available else None,
                "calls": tok_day.get("calls", 0) if tok_available else None,
            }
        )

    merged_by_id: dict[str, dict] = {}
    for item in journal_stats.get("threads", []):
        merged_by_id[item["thread"]] = dict(item)

    for thread, tok_entry in tok_by_thread.items():
        if thread not in merged_by_id:
            merged_by_id[thread] = {
                "thread": thread,
                "kind": tok_entry["kind"],
                "received": 0,
                "admitted": 0,
                "replied": 0,
                "failed": 0,
                "partial": 0,
                "pending_review": 0,
                "last_active_at": tok_entry["last_active_at"],
                "last_active_day": tok_entry["last_active_day"],
                "spark": [0] * 7,
            }

    threads_out = []
    for thread, item in merged_by_id.items():
        kind = item["kind"]
        tok_entry = tok_by_thread.get(thread)
        tok_ts = tok_entry["last_active_at"] if tok_entry else None
        j_ts = item.get("last_active_at")
        last_active_at = max((ts for ts in (j_ts, tok_ts) if ts is not None), default=None)

        sessions_out = []
        if tok_entry and tok_entry.get("sessions"):
            ordered_sessions = sorted(
                tok_entry["sessions"].values(),
                key=lambda s: (-s["tokens"], -s["calls"], s["sender"]),
            )[:6]
            for s in ordered_sessions:
                short_sender = short_thread_id(s["sender"])
                sessions_out.append(
                    {
                        "label": umo_names.get(s["umo"], ""),
                        "short_id": short_sender,
                        "tokens": s["tokens"],
                        "calls": s["calls"],
                        "last_active_at": s["last_active_at"],
                    }
                )

        whitelisted = (
            thread in config.allowed_groups if kind == "group" else thread in config.allowed_users
        )
        threads_out.append(
            {
                "thread": thread,
                "kind": kind,
                "name": thread_names.get(thread, ""),
                "short_id": short_thread_id(thread),
                "whitelisted": whitelisted,
                "received": item["received"],
                "admitted": item["admitted"],
                "replied": item["replied"],
                "failed": item["failed"],
                "partial": item["partial"],
                "pending_review": item["pending_review"],
                "last_active_at": last_active_at,
                "last_active_day": item["last_active_day"],
                "spark": item["spark"],
                "monthly_tokens": monthly_tokens_by_thread.get(thread, {}),
                "tokens": tok_entry["tokens"] if tok_entry else 0,
                "calls": tok_entry["calls"] if tok_entry else 0,
                "sessions": sessions_out,
            }
        )

    threads_out.sort(
        key=lambda t: (-t["received"], -t["tokens"], -t["replied"], t["thread"])
    )
    threads_out = threads_out[:50]

    summary = dict(journal_stats.get("summary") or {})
    if len(merged_by_id) > len(journal_stats.get("threads", [])):
        summary["active_threads"] = len(merged_by_id)
        summary["active_groups"] = sum(
            1 for item in merged_by_id.values() if item["kind"] == "group"
        )
        summary["active_privates"] = sum(
            1 for item in merged_by_id.values() if item["kind"] == "private"
        )

    enriched_stats = {
        **journal_stats,
        "daily_split": enriched_split,
        "month_token_dates": token_stats["month_token_dates"],
        "summary": summary,
        "threads": threads_out,
    }
    return enriched_stats, tokens_public
