"""Account-scoped profile validation and Dashboard operations."""

import asyncio
import base64
import hashlib
import json
import secrets
from dataclasses import replace

from .config import MAX_IMAGE_BYTES, NativeConfig
from .connection_probe import identity_hash
from .login_session import LoginError
from .native_client import MediaError, NativeAPIError, NativeClient, validate_image_bytes

FIELDS = {"nickname", "signature", "patSuffix", "gender"}
MIN_VERSION = (4, 10, 0)
UNCONFIRMED = "暂时无法确认保存结果，请稍后刷新。"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def valid_patch(fields):
    if not isinstance(fields, dict) or not fields or fields.keys() - FIELDS:
        return False
    for name, value in fields.items():
        if not isinstance(value, str):
            return False
        elif name == "nickname" and (not value.strip() or len(value.encode()) > 64):
            return False
        elif name == "patSuffix" and len(value.encode()) > 16:
            return False
        elif name == "gender" and value not in ("male", "female"):
            return False
        elif name == "signature" and sum(1 if c.isascii() else 2 for c in value) > 60:
            return False
    return True


async def generate_signature(context):
    # The Dashboard has no chat session. Use the default provider without account data.
    theme = secrets.choice(("人生感悟", "遗憾与释怀", "温柔与治愈",
        "相遇与离别", "时光与回忆", "平凡的幸福",
        "深夜的心事", "好奇心"))
    try:
        async with asyncio.timeout(60):
            provider = await context.get_current_chat_provider_id("")
            response = await context.llm_generate(
                chat_provider_id=provider,
                prompt=(
                    f"以「{theme}」为灵感，每次创作一句独一无二的中文个性签名，"
                    "简短有深意，富有诗意与情感，能触动人心、引发共鸣，让人欣赏并回味。"
                    "风格自然高级，不落俗套，避免鸡汤和重复。"
                    "不超过 24 个字，只输出一行签名正文，不要标题、引号或解释。"
                ),
            )
    except TimeoutError:
        return {"reason": "生成超时，请稍后再试。"}
    except Exception:
        return {"reason": "无法生成签名，请检查 AstrBot 的默认对话模型。"}
    text = getattr(response, "completion_text", None)
    value = text.strip() if isinstance(text, str) else ""
    if (not value or not value.isprintable() or len(value.splitlines()) != 1
            or not valid_patch({"signature": value})):
        return {"reason": "生成的签名不符合微信要求，请重新生成。"}
    return {"signature": value}


def matches(profile, fields):
    return all(profile.get(k) == v for k, v in fields.items())


def image_result(data):
    mime = validate_image_bytes(data)
    return {"image": f"data:{mime};base64," + base64.b64encode(data).decode("ascii")}


def public_profile(value):
    fields = FIELDS | {
        "alias",
        "accountId",
        "username",
        "avatarAvailable",
        "avatarRevision",
        "syncedAt",
    }
    result = {k: value.get(k) for k in fields}
    result["cover"] = {k: value.get("cover", {}).get(k) for k in ("available", "revision")}
    return result


class ProfilePanel:
    def __init__(self, kv):
        self.kv = kv
        self.locks = {}

    async def handle(self, bot, args):
        action = args.get("action")
        params = {
            "read": set(),
            "sync": set(),
            "avatar": set(),
            "cover": set(),
            "qr-code": set(),
            "reset": set(),
            "patch": {"fields"},
            "save_location": {"item"},
            "delete_location": {"id"},
            "upload": {"kind", "image"},
        }
        if not isinstance(action, str) or action not in params:
            raise LoginError("未知操作", 400)
        required = {"bot_id", "action"} | params[action]
        if action not in ("read", "sync"):
            required.add("revision")
        if args.keys() != required:
            raise LoginError("参数无效", 400)
        try:
            cfg = NativeConfig.from_dict(bot)
            token = await asyncio.to_thread(cfg.load_token)
            admin = None
            if cfg.admin_token_file:
                try:
                    admin = await asyncio.to_thread(
                        replace(cfg, token="", token_file=cfg.admin_token_file).load_token
                    )
                except ValueError:
                    pass
            local = action in ("save_location", "delete_location")
            if not local and action not in ("read", "sync", "avatar", "cover") and not admin:
                raise LoginError("需要可用的 Admin Token", 403)
            async with NativeClient.from_config(cfg, token) as client:
                async with self.locks.setdefault(bot["id"], asyncio.Lock()):
                    return await self.perform(client, cfg, admin, args)
        except NativeAPIError as error:
            if error.status in (401, 403):
                return {"reason": "Native 权限不足，请检查凭据与授权范围。"}
            if error.status in (404, 405):
                return {"reason": "未找到资料或接口，请确认 Native 已升级到 v4.10.0。"}
            return {"reason": "Native 请求失败，请检查连接和资料。"}
        except (ValueError, MediaError):
            return {"reason": "配置、资料或图片格式无效。"}

    async def perform(self, client, cfg, admin, args):
        action = args["action"]
        server = (await client.status()).get("serverId")
        if client.native_version and client.native_version < MIN_VERSION:
            return {"reason": "个人资料管理需要 Native v4.10.0 或更高版本。"}
        profile = public_profile(await client.own_profile(refresh=action == "sync"))
        locations = None
        if action in ("read", "sync", "save_location", "delete_location"):
            from . import location

            if server and profile["username"]:
                places = location.saved_key(
                    args["bot_id"], identity_hash(cfg), server, profile["username"]
                )
                locations = await location.manage_saved(self.kv, places, args, cfg.enable_location)
            if action in ("save_location", "delete_location"):
                if locations is None:
                    raise LoginError("无法确认微信账号，请重新连接。", 409)
                return locations
        scope = digest([args["bot_id"], identity_hash(cfg), server, profile["username"]])
        key = "profile:" + scope
        record = await self.kv.get_kv_data(key, {})
        # Older panels used one account-wide flag. Keep uncertain resets protected
        # without blocking unrelated edits or asking the user to clear a flag.
        unresolved = dict(record.get("unresolved", {}))
        if record.get("status") == "needs_review" and "unresolved" not in record:
            unresolved[record["action"]] = record["id"]
        revision = digest([key, record, {k: v for k, v in profile.items() if k != "syncedAt"}])
        # Loading an avatar can change its cache revision while the form is open.
        edit_revision = digest([key, {k: profile[k] for k in FIELDS}])
        if action in ("read", "sync"):
            return dict(
                profile=profile,
                contactScope=scope if server and profile["username"] else None,
                locations=locations,
                editable=bool(admin and server and profile["username"]),
                revision=revision,
                editRevision=edit_revision,
                mode=cfg.profile_management_mode,
                version=".".join(map(str, client.native_version or ())),
            )
        if revision != args["revision"] and not (
            action == "patch" and edit_revision == args["revision"]
        ):
            return {"reason": "账号或资料已变化，请刷新后核对。"}
        if action in ("avatar", "cover"):
            return image_result(await client.profile_image(action))
        if not server or not profile["username"]:
            return {"reason": "无法确认服务或账号身份。"}
        async with NativeClient.from_config(cfg, admin) as writer:
            if action == "qr-code":
                return image_result(await writer.profile_image(action))
            operation = action
            if action == "upload":
                if (
                    args["kind"] not in ("avatar", "cover")
                    or not isinstance(args["image"], str)
                    or len(args["image"]) > 4 * ((MAX_IMAGE_BYTES + 2) // 3)
                ):
                    raise ValueError
                data = base64.b64decode(args["image"], validate=True)
                validate_image_bytes(data)
                operation = args["kind"] + ":" + hashlib.sha256(data).hexdigest()
            elif action == "patch":
                fields = args["fields"]
                if not valid_patch(fields):
                    return {"reason": "请检查资料格式和长度。"}
                operation = "patch:" + digest(fields)
            elif action != "reset":
                raise ValueError
            if operation in unresolved:
                if action == "reset":
                    return {"reason": "上次重置结果未知，已避免重复重置。"}
                if action != "patch" or not matches(await client.own_profile(refresh=True), fields):
                    return {"reason": UNCONFIRMED}
                previous_id = unresolved.pop(operation)
                await self.kv.put_kv_data(
                    key,
                    dict(id=previous_id, action=action, status="success", unresolved=unresolved),
                )
                return {"ok": True}
            intent_id = secrets.token_hex(16)
            intent = dict(
                id=intent_id,
                action=action,
                status="needs_review",
                unresolved={**unresolved, operation: intent_id},
            )
            await self.kv.put_kv_data(key, intent)
            result = {"ok": True}
            try:
                if action == "reset":
                    result = image_result(await writer.profile_image("qr-code", reset=True))
                elif action == "upload":
                    await writer.upload_profile_image(args["kind"], data)
                else:
                    changed = await writer.update_profile(fields)
            except (NativeAPIError, MediaError) as error:
                if isinstance(error, NativeAPIError) and error.status in (
                    400,
                    401,
                    403,
                    404,
                    405,
                    413,
                    422,
                ):
                    await self.kv.put_kv_data(
                        key, {**intent, "status": "failed", "unresolved": unresolved}
                    )
                    raise
                if action != "patch":
                    return {"reason": UNCONFIRMED}
                changed = None
            if action == "patch" and (changed is None or not matches(changed, fields)):
                # A failed readback is not a rejected write. Keep its original intent.
                try:
                    latest = await client.own_profile(refresh=True)
                except NativeAPIError:
                    return {"reason": UNCONFIRMED}
                if not matches(latest, fields):
                    if changed is None:
                        return {"reason": UNCONFIRMED}
                    await self.kv.put_kv_data(
                        key, {**intent, "status": "failed", "unresolved": unresolved}
                    )
                    return {"reason": "微信未保存全部修改，请检查填写内容。"}
            await self.kv.put_kv_data(
                key, {**intent, "status": "success", "unresolved": unresolved}
            )
            return result
