"""Read-only connection checks and statistics for the AstrBot Plugin View."""

import asyncio
from datetime import datetime

from astrbot.api import logger
from astrbot.api.star import StarTools
from astrbot.api.web import json_response, request

from . import attachment_panel
from .account_panel import AccountPanel
from .config import PLUGIN_ID, NativeConfig
from .connection_probe import probe_connection, saved_robots
from .contact_panel import ContactPanel
from .group_panel import GroupPanel
from .login_session import LoginError
from .own_profile import ProfilePanel, generate_signature
from .panel_analytics import (
    ThreadNameCache,
    merge_panel_data,
    read_token_usage,
    resolve_thread_names,
)
from .state import read_statistics, state_path


def _json(data):
    return json_response(data, headers={"Cache-Control": "no-store"})


def _result(reason="", online=None):
    return _json(
        {
            "state": "failed" if online is None else "connected",
            "wechat_online": online,
            "reason": reason,
        }
    )


class ConnectionView:
    def __init__(self, context, login_sessions=None):
        self.context = context
        self.login_sessions = login_sessions
        self.account_panel = AccountPanel(context, login_sessions)
        self._name_cache = ThreadNameCache()
        self.profiles = ProfilePanel(login_sessions.kv) if login_sessions else None
        self.group_panel = GroupPanel(login_sessions.kv) if login_sessions else None
        self.contact_panel = ContactPanel(login_sessions.kv) if login_sessions else None

    async def accounts(self):
        try:
            self._authorize_login()
            if request.query:
                raise LoginError("账号请求参数无效", 400)
            return _json(await self.account_panel.handle(await request.json()))
        except LoginError as error:
            return json_response(
                {"reason": error.reason},
                status_code=error.status,
                headers={"Cache-Control": "no-store"},
            )
        except Exception:
            return _json({"reason": "账号操作未确认，请刷新核对配置和 Native 权限。"})

    async def attachments(self):
        return await attachment_panel.endpoint(self, "json")

    async def attachment_upload(self, bot_id):
        return await attachment_panel.endpoint(self, "upload", bot_id=bot_id)

    async def attachment_download(self):
        return await attachment_panel.endpoint(self, "download")

    async def groups(self):
        return await self._directory(self.group_panel, "群聊")

    async def contacts(self):
        return await self._directory(self.contact_panel, "联系人")

    async def _directory(self, panel, title):
        action = None
        try:
            self._authorize_login()
            values = await request.json()
            if not isinstance(values, dict) or request.query:
                raise LoginError(f"{title}请求参数无效", 400)
            raw_action = values.get("action")
            action = raw_action[:32] if isinstance(raw_action, str) else None
            bot = next((r for r in saved_robots(self.context, enabled_only=True)
                        if r["id"] == values.get("bot_id")), None)
            if not bot:
                raise LoginError("请选择已启用的机器人", 404)
            if panel is self.contact_panel:
                adapter = (
                    self.context.get_platform_inst(bot["id"])
                    if getattr(self.context, "platform_manager", None)
                    else None
                )
                return _json(
                    await panel.handle(bot, values, actor=request.username, adapter=adapter)
                )
            return _json(await panel.handle(bot, values))
        except LoginError as error:
            return json_response(
                {"reason": error.reason},
                status_code=error.status,
                headers={"Cache-Control": "no-store"},
            )
        except Exception as error:
            logger.warning(
                "WeChat Native 面板请求失败：panel=%s action=%s error=%s",
                "contacts" if panel is self.contact_panel else "groups",
                action or "unknown",
                type(error).__name__,
            )
            return _json({"reason": f"{title}请求未完成，请刷新核对。"})

    async def profile(self):
        try:
            self._authorize_login()
            values = await request.json()
            if not isinstance(values, dict) or request.query:
                raise LoginError("资料请求参数无效", 400)
            bot = next((r for r in saved_robots(self.context, enabled_only=True)
                        if r["id"] == values.get("bot_id")), None)
            if not bot:
                raise LoginError("请选择已启用的机器人", 404)
            if values.get("action") == "signature" and set(values) == {"action", "bot_id"}:
                return _json(await generate_signature(self.context))
            if values.get("action") == "signal" and set(values) == {"action", "bot_id"}:
                adapter = self.context.get_platform_inst(bot["id"])
                config = NativeConfig.from_dict(bot)
                active = getattr(adapter, "native_config", None)
                if (active and active.account_id == config.account_id
                        and active.api_url == config.api_url):
                    return _json({"signal": getattr(adapter, "profile_signal", None)})
                return _json({"signal": None})
            return _json(await self.profiles.handle(bot, values))
        except LoginError as error:
            return json_response({"reason": error.reason}, status_code=error.status,
                                 headers={"Cache-Control": "no-store"})
        except Exception:
            return _json({"reason": "请求未完成，请稍后刷新。"})

    def _robots(self):
        # Read saved settings, including disabled/unstartable robots. Never use
        # the adapter constructor here: it opens the persistent message journal.
        return saved_robots(self.context)

    async def bots(self):
        robots = await self.account_panel.visible(self._robots())
        return _json({"bots": [{"id": robot["id"]} for robot in robots]})

    async def panel(self):
        bot_id = request.query.get("bot_id", "")
        robot = next((robot for robot in self._robots() if robot["id"] == bot_id), None)
        if robot is None:
            return _json({"reason": "请选择已保存的 WeChat Native 机器人"})
        try:
            config = NativeConfig.from_dict(robot)
        except (TypeError, ValueError):
            return _json({"reason": "配置无效，请检查机器人配置"})
        now = datetime.now().astimezone()
        period = request.query.get("period")
        if period == "today":
            range_days = 1
        elif period == "month":
            range_days = now.day
        else:
            raw_days = request.query.get("days", "7")
            range_days = int(raw_days) if raw_days in {"1", "7", "30"} else 7
        path = state_path(
            StarTools.get_data_dir(PLUGIN_ID), config.api_url, config.account_id, bot_id
        )
        journal_stats, token_stats = await asyncio.gather(
            asyncio.to_thread(read_statistics, path, range_days=range_days, now=now),
            read_token_usage(
                self.context, bot_id, config.account_id, range_days=range_days, now=now
            ),
        )
        candidate_threads = list(
            dict.fromkeys(
                [
                    *(item["thread"] for item in journal_stats.get("threads", [])),
                    *token_stats.get("by_thread", {}).keys(),
                ]
            )
        )
        sub_umos: list[str] = []
        for thread_entry in token_stats.get("by_thread", {}).values():
            for umo in thread_entry.get("sessions", {}):
                sub_umos.append(umo)
                if len(sub_umos) >= 30:
                    break
            if len(sub_umos) >= 30:
                break
        thread_names, umo_names = await resolve_thread_names(
            self.context,
            config,
            bot_id,
            candidate_threads,
            sub_umos,
            self._name_cache,
        )
        statistics, tokens = merge_panel_data(
            journal_stats, token_stats, config, thread_names, umo_names
        )
        return _json(
            {
                "statistics": statistics,
                "tokens": tokens,
                "config": {
                    **{
                        key: getattr(config, key)
                        for key in (
                            "enable_private_reply",
                            "group_reply_mode",
                            "enable_media",
                            "enable_group_summary",
                            "enable_history_tools",
                            "enable_wechat_actions",
                            "enable_group_red_packet_reply",
                            "unique_session",
                        )
                    },
                    "allowed_users": len(config.allowed_users),
                    "allowed_groups": len(config.allowed_groups),
                },
            }
        )

    async def check(self):
        bot_id = request.query.get("bot_id", "")
        robot = next((robot for robot in self._robots() if robot["id"] == bot_id), None)
        if robot is None:
            return _result("请选择已保存的 WeChat Native 机器人")
        return _json((await probe_connection(robot)).public())

    def _authorize_login(self):
        # The pinned AstrBot AuthService authenticates one configured Dashboard
        # account (no separate role API). PluginRequest.username is supplied by
        # its authenticated plugin router, never by a browser parameter.
        username = request.username
        if not username:
            raise LoginError("请先登录 AstrBot Dashboard", 401)
        dashboard = self.context.get_config().get("dashboard")
        admin = dashboard.get("username") if isinstance(dashboard, dict) else None
        if not isinstance(admin, str) or not admin.strip() or username != admin:
            raise LoginError("需要已验证的 Dashboard 管理员权限", 403)

    async def _login(self, action):
        try:
            self._authorize_login()
            post = action in ("start", "logout")
            values = await request.json() if post else dict(request.query.items())
            allowed = {"bot_id", "retry"} if action == "start" else {"bot_id", "generation"}
            if action == "logout":
                allowed = {"bot_id", "confirm"}
            if (not isinstance(values, dict) or set(values) - allowed
                    or not isinstance(values.get("bot_id"), str)
                    or not values["bot_id"]):
                raise LoginError("登录请求参数无效", 400)
            if any(len(request.query.getlist(key)) != 1 for key in request.query.keys()):
                raise LoginError("登录请求参数重复", 400)
            bot = next((r for r in saved_robots(self.context, enabled_only=True)
                        if r["id"] == values["bot_id"]), None)
            if bot is None:
                raise LoginError("请选择已启用的 WeChat Native 机器人", 404)
            if action == "start":
                retry = values.get("retry", False)
                if type(retry) is not bool:
                    raise LoginError("登录请求参数无效", 400)
                result = await self.login_sessions.start(bot, retry=retry)
            elif action == "logout":
                if values.get("confirm") is not True or request.query:
                    raise LoginError("请确认退出当前微信登录", 400)
                result = await self.login_sessions.logout(bot)
            elif action == "status":
                if "generation" in values:
                    raise LoginError("登录请求参数无效", 400)
                result = await self.login_sessions.status(bot)
            else:
                value = values.get("generation", "")
                if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
                    raise LoginError("二维码代次无效", 400)
                generation = int(value) if len(value) <= 10 else 0
                if generation < 1:
                    raise LoginError("二维码代次无效", 400)
                result = await self.login_sessions.qr(bot, generation)
            return _json(result)
        except LoginError as error:
            return json_response({"reason": error.reason}, status_code=error.status,
                                 headers={"Cache-Control": "no-store"})

    async def login_start(self):
        return await self._login("start")

    async def logout(self):
        return await self._login("logout")

    async def login_status(self):
        return await self._login("status")

    async def login_qr(self):
        return await self._login("qr")
