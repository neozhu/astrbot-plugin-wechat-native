"""Durable coordination of Native v2.3.0 login attempts; QR bytes stay in memory."""

import asyncio
import base64
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from astrbot.api import logger

from .config import NativeConfig
from .connection_probe import identity_hash, probe_connection
from .native_client import NativeAPIError, NativeClient

TERMINAL_STATES = {
    "succeeded",
    "expired",
    "failed",
    "rejected",
    "cancelled",
    "needs_login",
    "needs_review",
}
ACTIVE_STATES = {
    "pending",
    "starting",
    "resuming",
    "authenticating",
    "queued",
    "running",
    "awaiting_scan",
    "awaiting_approval",
}
LOGIN_SERVICES = (
    "heartbeat",
    "automatic_authentication",
    "saved_device_login",
    "qr_login",
    "login_poll",
    "account_authentication",
    "native_envelope",
    "other",
)


def _login_diagnostic(state, service, code):
    if (
        state == "failed"
        and service in LOGIN_SERVICES
        and type(code) is int
        and (-(2**31) <= code < 2**31)
    ):
        return {"service": service, "service_code": code}
    return {}


class LoginError(Exception):
    def __init__(self, reason, status=409):
        super().__init__(reason)
        self.reason, self.status = reason, status


class LoginSessionManager:
    def __init__(self, kv):
        self.kv = kv
        self._locks = {}

    def _lock(self, bot):
        return self._locks.setdefault(bot["id"], asyncio.Lock())

    def _config_key(self, bot):
        try:
            config = NativeConfig.from_dict(bot)
        except (TypeError, ValueError):
            raise LoginError("连接配置无效，请检查机器人配置", 400) from None
        identity = identity_hash(config)
        return config, f"connection_login:{bot['id']}:{identity}", identity

    async def _read(self, key, identity):
        value = await self.kv.get_kv_data(key, None)
        if value is None:
            return None
        if (
            not isinstance(value, dict)
            or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1
            or value.get("identity_hash") != identity
            or not isinstance(value.get("idempotency_key"), str)
            or not value["idempotency_key"]
            or not isinstance(value.get("created_at"), str)
            or type(value.get("force_qr", False)) is not bool
            or value.get("state") not in ACTIVE_STATES | TERMINAL_STATES
            or (
                value.get("operation_id") is not None
                and (not isinstance(value["operation_id"], str) or not value["operation_id"])
            )
        ):
            logger.warning("Native 登录记录无效，已拒绝恢复")
            raise LoginError("登录记录无效，请管理员检查持久化存储", 503)
        return value

    async def _client(self, config):
        try:
            if not config.admin_token_file:
                raise ValueError
            token = await asyncio.to_thread(
                replace(config, token="", token_file=config.admin_token_file).load_token
            )
        except (TypeError, ValueError):
            raise LoginError("Admin Token 文件不可读或无效，请检查挂载与权限", 403) from None
        return NativeClient(config.api_url, config.account_id, token, request_timeout=5)

    @staticmethod
    def _public(value):
        state = value["state"]
        return {
            "state": state,
            "qr_available": False,
            **_login_diagnostic(state, value.get("service"), value.get("service_code")),
        }

    async def _fetch(self, client, key, record):
        value = await client.login_status(record["operation_id"])
        return await self._save_operation(key, record, value)

    async def _save_operation(self, key, record, value):
        result = value["result"]
        state = value["state"]
        diagnostic = _login_diagnostic(state, result.get("service"), result.get("serviceCode"))
        record = {
            **record,
            "operation_id": value["id"],
            "state": state,
            "service": diagnostic.get("service"),
            "service_code": diagnostic.get("service_code"),
        }
        await self.kv.put_kv_data(key, record)
        public = self._public(record)
        if state == "awaiting_scan" and result.get("qrAvailable") is True:
            public["qr_available"] = True
            public["qr_generation"] = result["qrGeneration"]
        return record, public

    @staticmethod
    def _native_error(error):
        if error.status in (401, 403):
            return LoginError("Admin Token 无权登录该账号，请检查授权", 403)
        if error.status == 409:
            return LoginError("登录任务冲突或二维码已更新，请刷新原任务状态", 409)
        return LoginError("Native 登录请求失败，请检查服务后重试", 502)

    async def logout(self, bot):
        async with self._lock(bot):
            return await self._logout_unlocked(bot)

    async def _logout_unlocked(self, bot, *, allow_disabled=False):
        if not allow_disabled and bot.get("enable") is False:
            raise LoginError("机器人已切换，请刷新")
        try:
            config, key, identity = self._config_key(bot)
            async with await self._client(config) as client:
                record = await self._read(key, identity)
                if not record or not record.get("logout_pending"):
                    account = await client.account()
                    if (
                        account.get("id") != config.account_id
                        or account.get("authenticated") is not True
                    ):
                        raise LoginError("当前账号未登录，请刷新连接状态")
                    record = {
                        "schema_version": 1,
                        "identity_hash": identity,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "idempotency_key": str(uuid4()),
                        "operation_id": None,
                        "state": "needs_review",
                        "logout_pending": True,
                    }
                    await self.kv.put_kv_data(key, record)
                return await self._finish_logout(client, key, record)
        except LoginError:
            raise
        except NativeAPIError as error:
            if error.status in (401, 403):
                raise LoginError("Admin Token 无权退出该账号", 403) from None
            raise LoginError("退出结果未确认，请检查 Native 服务及版本", 502) from None
        except Exception:
            raise LoginError("无法确认退出状态，请检查服务和存储", 503) from None

    @staticmethod
    def _evaluate_logout_receipt(value):
        state = value["state"]
        result = value.get("result") or {}
        if state in ("queued", "submitting"):
            return ("pending", None)
        if state == "needs_review":
            return ("needs_review", None)
        if state == "failed":
            return ("failed", False)
        if state == "succeeded":
            outcome = result.get("remoteOutcome")
            if result.get("localCommitted") is True and outcome in (
                "confirmed",
                "not_attempted",
            ):
                return ("succeeded", outcome == "confirmed")
        return ("needs_review", None)

    async def _reconcile_logout(self, client, key, record):
        if not record or not record.get("logout_pending"):
            return record, None
        if not record.get("logout_id"):
            return record, "missing_id"
        value = await client.logout_status(record["logout_id"])
        verdict, remote_confirmed = self._evaluate_logout_receipt(value)
        if verdict in ("succeeded", "failed"):
            updated = {**record, "state": "needs_login", "logout_pending": False}
            await self.kv.put_kv_data(key, updated)
            return updated, (verdict, remote_confirmed)
        return record, verdict

    async def _finish_logout(self, client, key, record):
        # A logout receipt must never be polled as a login or used to fetch a QR.
        if not record.get("logout_id"):
            value = await client.start_logout(record["idempotency_key"])
            record = {**record, "logout_id": value["id"]}
            await self.kv.put_kv_data(key, record)
        verdict, remote_confirmed = ("pending", None)
        for _ in range(10):
            value = await client.logout_status(record["logout_id"])
            verdict, remote_confirmed = self._evaluate_logout_receipt(value)
            if verdict != "pending":
                break
            await asyncio.sleep(0.3)
        if verdict == "needs_review":
            raise LoginError("微信端退出结果不明，请在手机上核查登录设备")
        if verdict == "pending":
            raise LoginError("退出处理中，请稍后刷新")
        await self.kv.put_kv_data(key, {**record, "state": "needs_login", "logout_pending": False})
        if verdict == "failed":
            raise LoginError("微信端退出失败，请在手机上核查登录设备")
        return {"state": "logged_out", "remote_confirmed": remote_confirmed}

    async def start(self, bot, *, retry=False):
        async with self._lock(bot):
            if bot.get("enable") is False:
                raise LoginError("机器人已切换，请刷新")
            try:
                config, key, identity = self._config_key(bot)
                record = await self._read(key, identity)
                health = await probe_connection(bot)
                if health.auth_state != "unauthenticated" or health.health != "offline":
                    raise LoginError("当前账号无需扫码，或 Native 服务不可用", 409)
                async with await self._client(config) as client:
                    if record and record.get("logout_pending"):
                        # Refreshing a login panel must never submit a logout request.
                        outcome = None
                        if record.get("logout_id"):
                            record, outcome = await self._reconcile_logout(client, key, record)
                        if record.get("logout_pending"):
                            if not retry:
                                return self._public(record)
                            if outcome == "pending":
                                raise LoginError("退出处理中，请稍后刷新")
                            review_key = f"{key}:review:{record['idempotency_key']}"
                            await self.kv.put_kv_data(review_key, record)
                    if record and record.get("logout_id") and not retry:
                        return self._public(record)
                    if record and record["operation_id"]:
                        if record["state"] in TERMINAL_STATES:
                            public = self._public(record)
                        else:
                            record, public = await self._fetch(client, key, record)
                        if record["state"] not in TERMINAL_STATES or not retry:
                            return public
                    if record is None or record["state"] in TERMINAL_STATES:
                        record = {
                            "schema_version": 1,
                            "identity_hash": identity,
                            "idempotency_key": str(uuid4()),
                            "operation_id": None,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                            "state": "pending",
                            "force_qr": retry,
                        }
                    # Persist even on retries: a failed earlier write must never reach Native.
                    await self.kv.put_kv_data(key, record)
                    force_qr = record.get("force_qr", False)
                    value = await client.start_login(record["idempotency_key"], force_qr=force_qr)
                    _, public = await self._save_operation(key, record, value)
                    return public
            except LoginError:
                raise
            except NativeAPIError as error:
                raise self._native_error(error) from None
            except Exception:
                logger.warning("Native 登录持久化不可用，已停止本次操作")
                raise LoginError("登录存储不可用，请稍后重试", 503) from None

    async def status(self, bot):
        async with self._lock(bot):
            try:
                config, key, identity = self._config_key(bot)
                record = await self._read(key, identity)
                if not record:
                    return {"state": "idle", "qr_available": False}
                if record.get("logout_pending") and record.get("logout_id"):
                    async with await self._client(config) as client:
                        record, _ = await self._reconcile_logout(client, key, record)
                if not record["operation_id"] or record["state"] in TERMINAL_STATES:
                    return self._public(record)
                async with await self._client(config) as client:
                    _, public = await self._fetch(client, key, record)
                    return public
            except LoginError:
                raise
            except NativeAPIError as error:
                raise self._native_error(error) from None
            except Exception:
                logger.warning("Native 登录状态读取失败")
                raise LoginError("登录存储不可用，请稍后重试", 503) from None

    async def qr(self, bot, generation):
        async with self._lock(bot):
            try:
                config, key, identity = self._config_key(bot)
                record = await self._read(key, identity)
                if not record or not record["operation_id"]:
                    raise LoginError("请先准备登录任务")
                async with await self._client(config) as client:
                    _, public = await self._fetch(client, key, record)
                    if (
                        not public["qr_available"]
                        or type(generation) is not int
                        or generation != public.get("qr_generation")
                    ):
                        raise LoginError("二维码已更新或失效，请刷新登录状态")
                    image = await client.login_qr(record["operation_id"], generation)
                return {
                    "image": "data:image/png;base64," + base64.b64encode(image).decode("ascii"),
                    "generation": generation,
                }
            except LoginError:
                raise
            except NativeAPIError as error:
                raise self._native_error(error) from None
            except Exception:
                logger.warning("Native 二维码读取失败")
                raise LoginError("二维码读取失败，请稍后重试", 503) from None
