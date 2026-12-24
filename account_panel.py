"""Dashboard-managed Native accounts, each with its own AstrBot platform identity."""

import asyncio
import hashlib
import json
import re
from copy import deepcopy
from uuid import uuid4

from .config import DEFAULT_CONFIG, NativeConfig
from .connection_probe import canonical_api_url, identity_hash, saved_robots
from .login_session import TERMINAL_STATES, LoginError
from .native_client import MediaError, NativeAPIError, NativeClient
from .own_profile import image_result


def _url_hash(config):
    return hashlib.sha256(json.dumps([canonical_api_url(config)]).encode()).hexdigest()


class AccountPanel:
    def __init__(self, context, sessions):
        self.context = context
        self.sessions = sessions
        self.lock = asyncio.Lock()

    def _group_keys(self, robots, bot):
        root = re.sub(r"__wx_[a-f0-9]{12}$", "", bot["id"])
        cfg = NativeConfig.from_dict(bot)
        group_key = f"native_accounts_group:{root}:{_url_hash(cfg)}"
        legacy_key = None
        if root in robots:
            try:
                legacy_cfg = NativeConfig.from_dict(robots[root])
            except (TypeError, ValueError):
                legacy_cfg = None
            if legacy_cfg is not None:
                legacy_key = f"native_accounts:{root}:{identity_hash(legacy_cfg)}"
        return root, cfg, group_key, legacy_key

    @staticmethod
    def _normalize_group(root, group):
        entries = group.get("entries") if isinstance(group, dict) else None
        if isinstance(entries, dict) and root in entries:
            if entries[root].get("label") == "原账号":
                entries[root]["label"] = ""
        return group

    async def _load_group(self, robots, bot):
        root, cfg, group_key, legacy_key = self._group_keys(robots, bot)
        group = await self.sessions.kv.get_kv_data(group_key, None)
        if group is None and legacy_key:
            group = await self.sessions.kv.get_kv_data(legacy_key, None)
        if group is not None:
            self._normalize_group(root, group)
        return root, cfg, group_key, legacy_key, group

    async def _save_group(self, group_key, legacy_key, group):
        await self.sessions.kv.put_kv_data(group_key, group)
        if legacy_key:
            await self.sessions.kv.delete_kv_data(legacy_key)

    async def visible(self, robots):
        by_id = {r["id"]: r for r in robots}
        hidden = set()
        seen_groups = set()
        for bot in robots:
            if not re.fullmatch(r"(.+)__wx_[a-f0-9]{12}", bot["id"]):
                continue
            try:
                _, _, group_key, _, group = await self._load_group(by_id, bot)
            except (TypeError, ValueError):
                continue
            if group_key in seen_groups or not group or bot["id"] not in group.get("entries", {}):
                continue
            seen_groups.add(group_key)
            members = [r for r in robots if r["id"] in group["entries"]]
            if len(members) <= 1:
                continue
            if any(r.get("enable") for r in members):
                hidden.update(r["id"] for r in members if not r.get("enable"))
            else:
                hidden.update(r["id"] for r in members[1:])
        return [r for r in robots if r.get("enable") or r["id"] not in hidden]

    async def handle(self, args):
        if not isinstance(args, dict) or not isinstance(args.get("bot_id"), str):
            raise LoginError("账号请求参数无效", 400)
        action = args.get("action")
        logout = False
        fields = {"bot_id", "action"}
        if action == "add":
            fields |= {"label", "confirm"}
        elif action == "remove":
            fields |= {"account_id", "confirm"}
        elif action == "switch":
            fields |= {"account_id", "confirm"}
            if "logout" in args:
                logout = args["logout"]
                if type(logout) is not bool:
                    raise LoginError("账号请求参数无效", 400)
        elif action != "list":
            raise LoginError("不支持的账号操作", 400)
        extra = {"logout"} if action == "switch" else set()
        if (set(args) - extra) != fields or (action != "list" and args["confirm"] is not True):
            raise LoginError("请确认账号操作", 400)
        async with self.lock:
            robots = {b["id"]: b for b in saved_robots(self.context)}
            bot = robots.get(args["bot_id"])
            if not bot or bot.get("enable") is not True:
                raise LoginError("当前机器人已停用，请刷新", 409)
            async with self.sessions._lock(bot):
                try:
                    return await self._manage(robots, bot, args, logout=logout)
                except NativeAPIError as exc:
                    if exc.status in (401, 403):
                        raise LoginError("请配置可管理全部账号的独立 Admin Token", 403) from None
                    raise LoginError("Native 账号操作未确认，请刷新核对", 502) from None

    async def _manage(self, robots, bot, args, *, logout=False):
        root, cfg, group_key, legacy_key, group = await self._load_group(robots, bot)
        async with await self.sessions._client(cfg) as client:
            server = (await client.status()).get("serverId")
            if not isinstance(server, str) or not server:
                raise LoginError("无法验证 Native 服务身份")
            if group is None:
                group = {
                    "server": server,
                    "entries": {
                        bot["id"]: {
                            "account_id": cfg.account_id,
                            "label": "",
                            "state": "ready",
                        }
                    },
                }
            entries = group["entries"]
            if group["server"] != server or bot["id"] not in entries:
                raise LoginError("账号绑定与 Native 服务不一致")
            for name, item in entries.items():
                if item["state"] != "ready":
                    continue
                if name not in robots:
                    raise LoginError("机器人配置发生变化，请检查账号绑定")
                other = NativeConfig.from_dict(robots[name])
                if (
                    other.api_url != cfg.api_url
                    or other.account_id != item["account_id"]
                    or (name != bot["id"] and robots[name].get("enable"))
                ):
                    raise LoginError("机器人配置发生变化，请检查账号绑定")
            active_bot_id = bot["id"]
            if args["action"] == "add":
                await self._add(bot, group_key, legacy_key, group, root, args["label"])
            elif args["action"] == "switch":
                name = next(
                    (
                        name
                        for name, item in entries.items()
                        if item["account_id"] == args["account_id"] and item["state"] == "ready"
                    ),
                    None,
                )
                if not name or name == bot["id"] or self.context.get_platform_inst(name):
                    raise LoginError("请选择未启用的账号")
                target = robots[name]
                if any(
                    other is not target and other.get("account_id") == target["account_id"]
                    for other in saved_robots(self.context)
                ):
                    raise LoginError("该账号仍被其他机器人引用，请先核对配置")
                other_bots = [
                    robots[n]
                    for n, item in entries.items()
                    if item["state"] == "ready" and n not in (bot["id"], name)
                ]
                logout_result = await self._switch(
                    bot, target, logout=logout, other_bots=other_bots
                )
                result = {"bot_id": name}
                if logout_result is not None:
                    result["remote_confirmed"] = logout_result["remote_confirmed"]
                return result
            elif args["action"] == "remove":
                ready_names = [n for n, item in entries.items() if item["state"] == "ready"]
                if len(ready_names) <= 1:
                    raise LoginError("至少需保留一个微信账号")
                name = next(
                    (n for n in ready_names if entries[n]["account_id"] == args["account_id"]),
                    None,
                )
                if not name:
                    raise LoginError("请选择要移除的账号")
                target = robots[name]
                if any(
                    other is not target and other.get("account_id") == target["account_id"]
                    for other in saved_robots(self.context)
                ):
                    raise LoginError("该账号仍被其他机器人引用，请先核对配置")
                if name == bot["id"]:
                    fallback_name = next(n for n in ready_names if n != name)
                    await self._switch(bot, robots[fallback_name])
                    active_bot_id = fallback_name
                elif self.context.get_platform_inst(name):
                    raise LoginError("该账号仍在运行，请刷新状态")
                try:
                    await self._remove(group_key, legacy_key, group, target)
                except (LoginError, NativeAPIError) as exc:
                    if active_bot_id != bot["id"]:
                        if isinstance(exc, LoginError):
                            reason = exc.reason
                        elif exc.status in (401, 403):
                            reason = "请配置可管理全部账号的独立 Admin Token"
                        else:
                            reason = "Native 账号移除未确认，已切换至其他账号，请刷新核对"
                        return {"bot_id": active_bot_id, "reason": reason}
                    raise
            robots = {b["id"]: b for b in saved_robots(self.context)}
            ready = [(name, item) for name, item in entries.items() if item["state"] == "ready"]
            profiles = await asyncio.gather(*(self._profile(robots[name]) for name, _ in ready))
            payload = {
                "accounts": [
                    {
                        "account_id": item["account_id"],
                        "label": item["label"],
                        "current": name == active_bot_id,
                        "removable": len(ready) > 1 and profile.get("authenticated") is not True,
                        **profile,
                    }
                    for (name, item), profile in zip(ready, profiles, strict=True)
                ]
            }
            if args["action"] == "remove":
                payload["bot_id"] = active_bot_id
            return payload

    @staticmethod
    async def _profile(bot):
        """Use only the slot's cached self profile, including while signed out."""
        summary = {}
        try:
            cfg = NativeConfig.from_dict(bot)
            token = await asyncio.to_thread(cfg.load_token)
            async with (
                asyncio.timeout(3),
                NativeClient(cfg.api_url, cfg.account_id, token) as reader,
            ):
                account = await reader.account()
                if account.get("id") != cfg.account_id:
                    return {}
                if type(account.get("authenticated")) is bool:
                    summary["authenticated"] = account["authenticated"]
                    summary["online"] = (
                        account["authenticated"] and account.get("connection") == "online"
                    )
                username = account.get("ownUsername")
                summary["bound"] = bool(username)
                if not username:
                    return summary
                profile = await reader.own_profile()
                if profile.get("username") != username:
                    return summary
                for key in ("nickname", "alias"):
                    value = profile.get(key)
                    if isinstance(value, str) and value.strip():
                        summary[key] = value.strip()
                if profile.get("avatarAvailable") is True:
                    image = await reader.profile_image("avatar")
                    if len(image) <= 256 * 1024:
                        summary["avatar"] = image_result(image)["image"]
        except (ValueError, NativeAPIError, MediaError, TimeoutError):
            pass  # A missing profile or avatar must not block account management.
        return summary

    async def _offline(self, bot, client, *, cancel_qr=False):
        _, key, identity = self.sessions._config_key(bot)
        record = await self.sessions._read(key, identity)
        if record and record.get("logout_pending"):
            raise LoginError("退出尚未确认，请先核查登录状态")
        if record and record["state"] not in TERMINAL_STATES:
            if not record.get("operation_id"):
                raise LoginError("有待核查的登录任务")
            record, _ = await self.sessions._fetch(client, key, record)
            if cancel_qr and record["state"] == "awaiting_scan":
                value = await client.cancel_login(record["operation_id"])
                record, _ = await self.sessions._save_operation(key, record, value)
                for _ in range(6):
                    if record["state"] in TERMINAL_STATES:
                        break
                    await asyncio.sleep(0.2)
                    record, _ = await self.sessions._fetch(client, key, record)
            if record["state"] not in TERMINAL_STATES:
                raise LoginError("登录任务进行中，请等待二维码失效后再试")
        account = await client.account()
        if account.get("id") != bot["account_id"] or account.get("authenticated") is not False:
            raise LoginError("请先退出微信登录")

    async def _maybe_logout(self, bot, *, locked=False, allow_disabled=False):
        cfg, key, identity = self.sessions._config_key(bot)
        async with await self.sessions._client(cfg) as client:
            record = await self.sessions._read(key, identity)
            account = await client.account()
            if account.get("id") != bot["account_id"]:
                raise LoginError("Account ID 与 Native 返回的账号不一致")
            needs_logout = account.get("authenticated") is True or bool(
                record and record.get("logout_pending")
            )
        if not needs_logout:
            return None
        if locked:
            return await self.sessions._logout_unlocked(bot, allow_disabled=allow_disabled)
        async with self.sessions._lock(bot):
            return await self.sessions._logout_unlocked(bot, allow_disabled=allow_disabled)

    async def _switch(self, current, target, *, logout=False, other_bots=()):
        cfg = NativeConfig.from_dict(target)
        async with await self.sessions._client(cfg) as client:
            await self._offline(target, client)
        token = await asyncio.to_thread(cfg.load_token)
        async with NativeClient(cfg.api_url, cfg.account_id, token, request_timeout=5) as reader:
            if (await reader.account()).get("id") != cfg.account_id:
                raise LoginError("普通 Token 无法访问目标账号")
        logout_result = None
        if logout:
            logout_result = await self._maybe_logout(current, locked=True)
            for other in other_bots:
                extra = await self._maybe_logout(other, locked=False, allow_disabled=True)
                if extra is None:
                    continue
                if logout_result is None:
                    logout_result = extra
                else:
                    logout_result = {
                        "remote_confirmed": (
                            logout_result["remote_confirmed"] and extra["remote_confirmed"]
                        )
                    }
        async with await self.sessions._client(NativeConfig.from_dict(current)) as client:
            await self._offline(current, client, cancel_qr=True)
        config = self.context.get_config()
        manager = self.context.platform_manager
        await manager.terminate_platform(current["id"])
        current["enable"], target["enable"] = False, True
        try:
            config.save_config()
            await manager.load_platform(target)
            active = self.context.get_platform_inst(target["id"])
            if not active or active.native_config.account_id != cfg.account_id:
                raise LoginError("新账号启动失败")
        except (Exception, asyncio.CancelledError) as exc:
            current["enable"], target["enable"] = True, False
            await manager.terminate_platform(target["id"])
            config.save_config()
            await manager.load_platform(current)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise LoginError("切换失败，已恢复原机器人配置", 503) from None
        return logout_result

    async def _remove(self, group_key, legacy_key, group, target):
        name = target["id"]
        async with await self.sessions._client(NativeConfig.from_dict(target)) as client:
            await self._offline(target, client)
            group["entries"][name]["state"] = "removing"
            await self._save_group(group_key, legacy_key, group)
            try:
                await client.remove_account()
            except NativeAPIError as exc:
                if exc.status in (400, 401, 403, 409):
                    group["entries"][name]["state"] = "ready"
                    await self._save_group(group_key, legacy_key, group)
                raise
        config = self.context.get_config()
        config["platform"].remove(target)
        config.save_config()
        del group["entries"][name]
        await self._save_group(group_key, legacy_key, group)

    async def _add(self, bot, group_key, legacy_key, group, root, label):
        if (
            not isinstance(label, str)
            or not 1 <= len(label.strip()) <= 32
            or not label.isprintable()
        ):
            raise LoginError("请输入 1 至 32 字的账号备注", 400)
        label = label.strip()
        entries = group["entries"]
        prior = next((row for row in entries.values() if row["label"] == label), None)
        if prior and prior["state"] != "created":
            raise LoginError("该备注已使用或有待核查的创建请求")
        account = prior["account_id"] if prior else "wx_" + uuid4().hex[:12]
        name = root + "__" + account
        config = self.context.get_config()
        existing = next((b for b in config["platform"] if b.get("id") == name), None)
        if existing is not None:
            if not prior or existing.get("account_id") != account or existing.get("enable"):
                raise LoginError("机器人 ID 冲突")
            prior["state"] = "ready"
            await self._save_group(group_key, legacy_key, group)
            return
        child = deepcopy(DEFAULT_CONFIG)
        for field in ("server_url", "token_file", "admin_token_file", "profile_management_mode"):
            if field not in bot:
                continue
            child[field] = bot.get(field, "")
        if not child["token_file"]:
            raise LoginError("多账号需配置独立的 Token 文件")
        child.update(
            id=name,
            account_id=account,
            enable=False,
            enable_private_reply=False,
            group_reply_mode="disabled",
        )
        item = prior or {"account_id": account, "label": label, "state": "creating"}
        if not prior:
            entries[name] = item
            async with await self.sessions._client(NativeConfig.from_dict(child)) as client:
                await self._save_group(group_key, legacy_key, group)
                try:
                    await client.create_account()
                except NativeAPIError as exc:
                    if exc.status in (401, 403):
                        del entries[name]
                        await self._save_group(group_key, legacy_key, group)
                    raise
            item["state"] = "created"
            await self._save_group(group_key, legacy_key, group)
        config["platform"].append(child)
        try:
            config.save_config()
        except Exception:
            config["platform"].remove(child)
            raise LoginError("账号已创建，保存失败。请使用相同备注重新添加", 503) from None
        item["state"] = "ready"
        await self._save_group(group_key, legacy_key, group)
