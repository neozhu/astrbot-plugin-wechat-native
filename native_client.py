"""agent-wechat-native v1.5.1 /v1 transport; no AstrBot OpenAPI dependency."""

import asyncio
import base64
import binascii
import hashlib
import io
import ipaddress
import json
import mmap
import re
import socket
import ssl
import wave
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import url2pathname
from uuid import UUID

import aiohttp
from aiohttp.http_exceptions import LineTooLong
from astrbot.api import logger

from .config import (
    DEFAULT_VIDEO_MAX_MB,
    MAX_IMAGE_BYTES,
    MAX_PDF_BYTES,
    MAX_PDF_PAGES,
    MAX_PDF_TEXT_CHARS,
    MAX_VOICE_BYTES,
    MAX_VOICE_SECONDS,
    MEDIA_DOWNLOAD_TIMEOUT,
    STICKER_MAX_EDGE,
    VIDEO_SEND_TIMEOUT,
    VIDEO_TRANSFER_TIMEOUT,
    VOICE_SEND_TIMEOUT,
    NativeConfig,
)
from .state import cursor_number

_MAX_JSON_BYTES = 1024 * 1024
# Forwarded messages can carry both a rendered body and JSON-escaped chatHistory fields.
_MAX_MESSAGE_JSON_BYTES = 2 * _MAX_JSON_BYTES
# Native beta bounds serialized pagination rows at 32 MiB. Allow for the page envelope.
_MAX_MESSAGE_PAGE_JSON_BYTES = 33 * _MAX_JSON_BYTES
FORWARDED_ITEM_ID = re.compile(r"[0-9]{1,3}(?:_[0-9]{1,3}){0,4}")

_SAFE_CODES = {
    "clawbot_send_unsupported",
    "media_storage_unsafe",
    "operation_in_progress",
    "idempotency_key_expired",
    "recall_window_expired",
    "not_eligible",
    "group_change_uncertain",
    "group_change_rejected",
    "group_pin_limit_reached",
    "group_pin_rejected",
    "group_pin_uncertain",
    "article_blocked",
    "article_item_not_found",
    "idempotency_conflict",
    "login_challenge_superseded",
    "event_cursor_expired",
    "invalid_cursor",
    "unauthorized",
    "forbidden",
    "auth_required",
    "service_stopping",
    "session_superseded",
    "push_session_superseded",
    "not_found",
    "message_not_found",
    "article_link_required",
    "article_response_too_large",
    "article_unavailable",
    "article_upstream_rejected",
    "contact_discovery_rejected",
    "wecom_context_required",
    "wecom_contact_required",
    "contact_request_not_found",
    "contact_not_found",
    "contact_request_not_actionable",
    "invalid_recipient_reference",
    "stale_recipient_reference",
    "stale_contact_request",
    "stale_contact_version",
    "timeout",
    "account_not_found",
    "insufficient_scope",
    "media_not_cached",
    "file_upload_pending",
    "media_not_available",
    "media_asset_not_found",
    "chat_history_item_not_found",
    "media_preview_unavailable",
    "media_variant_unavailable",
    "media_metadata_unavailable",
    "media_metadata_invalid",
    "media_metadata_limit",
    "media_voice_length_missing",
    "media_server_id_missing",
    "media_key_missing",
    "media_identity_unavailable",
    "media_source_changed",
    "media_encoder_unavailable",
    "media_expired",
    "media_integrity_failed",
    "message_recalled",
    "recall_identity_mismatch",
    "recall_target_changed",
    "recall_target_unavailable",
    "unsupported_media",
    "unsupported_application_media",
    "unsupported_attachment_encryption",
    "unsupported_attachment_transport",
    "image_quality_unavailable",
    "image_size_limit",
    "source_size_limit",
    "image_decode_failed",
    "image_decode_limit",
    "image_format_unsupported",
    "wxgf_invalid",
    "wxgf_decode_failed",
    "wxgf_decoder_unavailable",
    "wxgf_decode_timeout",
    "wxgf_preview_limit",
    "mention_member_unavailable",
    "mention_group_membership_unavailable",
    "invalid_pat_request",
    "pat_reference_unavailable",
    "invalid_group_note_request",
    "group_note_unavailable",
    "group_contact_unavailable",
    "group_state_incomplete",
    "voice_duration_limit",
    "media_audio_invalid",
    "unsupported_voice_chunk",
    "sticker_source_unavailable",
    "sticker_source_not_allowed",
    "sticker_source_dns_not_public",
    "sticker_metadata_invalid",
    "invalid_sticker_id",
    "sticker_pack_not_added",
    "custom_sticker_not_found",
    "unsupported_sticker_send_format",
    "sticker_send_rejected",
    "media_queue_full",
    "media_service_rejected",
    "sticker_submission_needs_review",
    "sticker_pack_not_eligible",
    "sticker_pack_item_not_found",
    "sticker_pack_acquisition_rejected",
    "sticker_pack_detail_rejected",
    "sticker_pack_list_rejected",
    "sticker_pack_captions_rejected",
}

MEDIA_ERROR_MESSAGES = {
    "unavailable": "图片无法读取，请重新发送。",
    "expired": "引用的图片已失效，请重新发送。",
    "too_large": "图片太大，暂时无法处理。",
    "missing_scope": "图片读取功能未正确配置，请联系管理员。",
    "unsupported_format": "暂不支持这种图片格式。",
    "recalled": "",
    "recent_unavailable": "未找到你在本群最近2分钟发送的图片，请重新发送或引用图片。",
    "recent_attachment_unavailable": (
        "未找到你在本群最近2分钟发送的附件，请重新发送或引用图片、语音或 PDF 文件。"
    ),
}

PDF_ERROR_MESSAGES = {
    "unavailable": "PDF 文件无法读取，请重新发送。",
    "expired": "引用的 PDF 文件已失效，请重新发送。",
    "too_large": "PDF 文件太大，暂时无法处理。",
    "missing_scope": "文件读取功能未正确配置，请联系管理员。",
    "unsupported_format": "PDF 文件已损坏或格式无效，请检查后重试。",
    "recalled": "",
    "recent_unavailable": "未找到你在本群最近2分钟发送的 PDF 文件，请重新发送或引用该文件。",
    "encrypted_pdf": "该 PDF 文件已加密，暂时无法解析内容。",
    "empty_pdf_text": "未能从该 PDF 中提取到文字（可能是扫描件或纯图片 PDF），暂时无法解析。",
    "not_pdf": "",
}

VOICE_ERROR_MESSAGES = {
    "identity_changed": "",
    "transcription_failed": "微信语音转写不可用，请改用文字。",
    "unavailable": "语音无法读取，请重新发送。",
    "expired": "引用的语音已失效，请重新发送。",
    "too_large": "语音太大或时长超限，暂时无法处理。",
    "missing_scope": "语音读取功能未正确配置，请联系管理员。",
    "unsupported_format": "暂不支持这种音频格式。",
    "recalled": "",
    "recent_unavailable": "未找到你在本群最近2分钟发送的语音，请重新发送或引用语音。",
}

STICKER_ERROR_MESSAGES = {
    "unavailable": "引用的表情无法读取，请重新发送。",
    "expired": "引用的表情已失效，请重新发送。",
    "too_large": "表情太大，暂时无法处理。",
    "missing_scope": "表情读取功能未正确配置，请联系管理员。",
    "unsupported_format": "暂不支持这种表情格式。",
    "recalled": "",
}

_VARIANT_RANK = {"original": 0, "standard": 1, "thumbnail": 2}
_NON_TRANSFERABLE_STATES = {
    "available",
    "unavailable",
    "expired",
    "unsupported",
    "recalled",
    "failed",
}


def valid_message_page(items, limit):
    if not isinstance(items, list) or len(items) > limit + 100:
        return False
    if len(items) <= limit:
        return True
    # Native 4.8 extends the page only to finish its last media group.
    group_id = None
    for item in items[limit - 1 :]:
        group = item.get("mediaGroup") if isinstance(item, dict) else None
        current = group.get("id") if isinstance(group, dict) else None
        if not isinstance(current, str) or not current or group_id not in (None, current):
            return False
        group_id = current
    return True


class NativeAPIError(Exception):
    def __init__(self, status: int, code: str = "request_failed"):
        self.status = status
        self.code = code if code in _SAFE_CODES else "request_failed"
        super().__init__(f"Native API HTTP {status}: {self.code}")


class ArticleUnavailable(NativeAPIError):
    def __init__(self, reason, upstream_status):
        super().__init__(502, "article_unavailable")
        self.details = {}
        if reason in (
            "authorization_invalid",
            "destination_not_allowed",
            "timeout",
            "response_too_large",
            "fetch_failed",
            "redirect_not_allowed",
            "too_many_redirects",
            "http_status",
            "body_missing",
            "body_empty",
        ):
            self.details["reason"] = reason
            if (
                reason == "http_status"
                and type(upstream_status) is int
                and 100 <= upstream_status <= 599
            ):
                self.details["upstreamStatus"] = upstream_status


class _OversizedJSON(NativeAPIError):
    pass


class MediaError(Exception):
    def __init__(self, reason: str = "unavailable", *, media_kind: str = "image", byte_size=None):
        self.byte_size = byte_size
        self.media_kind = media_kind if media_kind in {"pdf", "voice", "sticker"} else "image"
        messages = {
            "pdf": PDF_ERROR_MESSAGES,
            "voice": VOICE_ERROR_MESSAGES,
            "sticker": STICKER_ERROR_MESSAGES,
        }.get(self.media_kind, MEDIA_ERROR_MESSAGES)
        self.reason = reason if reason in messages else "unavailable"
        self.user_message = messages[self.reason]
        super().__init__(f"Native media error: {self.reason}")


class QuotedMediaMetadataError(MediaError):
    """Native rejected the embedded quote's download metadata."""

    def __init__(self, *, media_kind: str = "image"):
        super().__init__("unavailable", media_kind=media_kind)


class StickerPreviewMismatch(MediaError):
    def __init__(self):
        super().__init__("unavailable", media_kind="sticker")


class SendError(Exception):
    """A retained send requires inspection. Never automatically create a new key."""

    def __init__(self, state: str, key: str, send_id: str | None = None, *, chunks=None):
        self.state, self.key, self.send_id = state, key, send_id
        self.chunks = chunks
        super().__init__(f"Native send requires inspection: {state}")


class GroupMembersUnavailable(ValueError):
    """Mention metadata could not be prepared; no send has been submitted."""

    def __init__(self, state: str, code: str = "operation_failed", operation_id: str | None = None):
        self.state = state
        self.code = "operation_failed"
        if isinstance(code, str) and code in {
            "operation_failed",
            "auth_required",
            "account_identity_mismatch",
            "members_unavailable",
            "timeout",
        }:
            self.code = code
        self.operation_id = None
        if operation_id is not None:
            try:
                self.operation_id = str(UUID(operation_id))
            except ValueError:
                pass
        super().__init__(
            f"Native 群成员资料不可用：状态 {self.state}，错误码 {self.code}，"
            f"操作 {self.operation_id or 'unknown'}"
        )


def _check_guard(guard) -> None:
    if guard is not None:
        guard()


def _effective_variant(asset: dict) -> str:
    actual = asset.get("actualVariant")
    if isinstance(actual, str) and actual:
        return actual
    variant = asset.get("variant")
    return variant if isinstance(variant, str) else ""


def _log_service_code(receipt):
    code = receipt.get("serviceCode") if isinstance(receipt, dict) else None
    if type(code) is int and -(2**31) <= code < 2**31:
        logger.warning("WeChat Native 微信拒绝发送：serviceCode=%d", code)


def _extract_job_error_code(job: dict) -> str:
    for key in ("error", "result"):
        val = job.get(key)
        if isinstance(val, dict) and isinstance(val.get("code"), str):
            return val["code"]
        if isinstance(val, str) and val:
            return val
    for key in ("reason", "errorCode", "code"):
        val = job.get(key)
        if isinstance(val, str) and val:
            return val
    return "request_failed"


def _map_media_code(
    code: str | None, *, quoted: bool = False, status: int = 0, media_kind: str = "image"
) -> MediaError:
    if status in {401, 403} or code in {"unauthorized", "forbidden", "insufficient_scope"}:
        return MediaError("missing_scope", media_kind=media_kind)
    if code == "message_recalled" or (status == 410 and code != "event_cursor_expired"):
        return MediaError("recalled", media_kind=media_kind)
    if status == 413 or code in {
        "image_size_limit",
        "source_size_limit",
        "wxgf_preview_limit",
        "voice_duration_limit",
    }:
        return MediaError("too_large", media_kind=media_kind)
    if code in {"media_expired", "chat_history_item_not_found"} or (
        quoted
        and status == 404
        and code in {"not_found", "media_not_cached", "media_asset_not_found"}
    ):
        return MediaError("expired", media_kind=media_kind)
    if code in {
        "unsupported_media",
        "unsupported_application_media",
        "unsupported_attachment_encryption",
        "unsupported_attachment_transport",
        "image_format_unsupported",
        "wxgf_invalid",
        "wxgf_decode_failed",
        "wxgf_decoder_unavailable",
        "wxgf_decode_timeout",
        "media_audio_invalid",
        "unsupported_voice_chunk",
    }:
        return MediaError("unsupported_format", media_kind=media_kind)
    return MediaError("unavailable", media_kind=media_kind)


def is_pdf_filename(filename: str | None) -> bool:
    if not isinstance(filename, str):
        return False
    cleaned = filename.strip()
    if (
        not cleaned
        or len(cleaned) > 255
        or "/" in cleaned
        or "\\" in cleaned
        or any(ord(c) < 32 or ord(c) == 127 for c in cleaned)
    ):
        return False
    return cleaned.lower().endswith(".pdf")


def validate_pdf_bytes(data: bytes, *, max_bytes: int = MAX_PDF_BYTES) -> str:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise MediaError("unavailable", media_kind="pdf")
    if len(data) > max_bytes:
        raise MediaError("too_large", media_kind="pdf")
    if data[:4].lower() == b"wxgf" or data.lstrip()[:1] == b"<":
        raise MediaError("unsupported_format", media_kind="pdf")
    header_pos = data[:1024].find(b"%PDF-")
    if header_pos < 0 or len(data) < header_pos + 8:
        raise MediaError("unsupported_format", media_kind="pdf")
    return "application/pdf"


def extract_pdf_text(
    data: bytes,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    max_pages: int = MAX_PDF_PAGES,
    max_chars: int = MAX_PDF_TEXT_CHARS,
) -> str:
    """Extract bounded text from an in-memory PDF. Nothing is written to disk."""
    validate_pdf_bytes(data, max_bytes=max_bytes)
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(bytes(data)), strict=False)
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception:
                decrypted = 0
            if not decrypted:
                raise MediaError("encrypted_pdf", media_kind="pdf")
        total_pages = len(reader.pages)
    except MediaError:
        raise
    except Exception:
        raise MediaError("unsupported_format", media_kind="pdf") from None
    if total_pages <= 0:
        raise MediaError("empty_pdf_text", media_kind="pdf")
    sections: list[str] = []
    size = 0
    try:
        for index in range(min(total_pages, max_pages)):
            text = (reader.pages[index].extract_text() or "").replace("\x00", "").strip()
            if not text:
                continue
            section = f"[第 {index + 1} 页]\n{text}"
            sections.append(section)
            size += len(section) + 2
            if size > max_chars:
                break
    except Exception:
        if not sections:
            raise MediaError("unsupported_format", media_kind="pdf") from None
    if not sections:
        raise MediaError("empty_pdf_text", media_kind="pdf")
    combined = "\n\n".join(sections)
    truncated = total_pages > max_pages or len(combined) > max_chars
    if len(combined) > max_chars:
        combined = combined[:max_chars].rstrip()
    if truncated:
        combined += f"\n\n[注：该 PDF 共 {total_pages} 页，内容已截取前部供分析]"
    return combined


def _jpeg_has_end_marker(data: bytes | bytearray) -> bool:
    """Walk JPEG framing; metadata may contain EOI bytes and a photo may have a trailer."""
    position = 2
    in_scan = False
    saw_scan = False
    while position < len(data):
        if in_scan:
            position = data.find(b"\xff", position)
            if position < 0:
                return False
        if data[position] != 0xFF:
            return False
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position == len(data):
            return False
        marker = data[position]
        position += 1
        if in_scan and (marker == 0x00 or 0xD0 <= marker <= 0xD7):
            continue
        if marker == 0xD9:
            return saw_scan
        if marker == 0x00 or 0xD0 <= marker <= 0xD8:
            return False
        if marker == 0x01:
            continue
        if position + 2 > len(data):
            return False
        length = int.from_bytes(data[position : position + 2], "big")
        if length < 2 or position + length > len(data):
            return False
        position += length
        if marker == 0xDA:
            saw_scan = True
            in_scan = True
        elif marker != 0xDC:
            in_scan = False
    return False


def _png_has_end_chunk(data: bytes | bytearray) -> bool:
    """Walk PNG chunks; allow trailing bytes after a valid zero-length IEND chunk."""
    position = 8
    has_image_data = False
    while position + 8 <= len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        end = position + 12 + length
        if end > len(data):
            return False
        chunk_type = data[position + 4 : position + 8]
        if chunk_type == b"IEND":
            return has_image_data and length == 0 and data[end - 4 : end] == b"\xae\x42\x60\x82"
        if chunk_type == b"IDAT" and length:
            has_image_data = True
        position = end
    return False


def _gif_sub_blocks_end(data: bytes | bytearray, position: int) -> int | None:
    while position < len(data):
        length = data[position]
        position += 1 + length
        if position > len(data):
            return None
        if length == 0:
            return position
    return None


def _gif_has_trailer(data: bytes | bytearray) -> bool:
    """Walk GIF blocks; a ';' inside extensions or pixel data is not the trailer."""
    if len(data) < 14 or not data.startswith((b"GIF87a", b"GIF89a")):
        return False

    def palette_size(packed: int) -> int:
        return 3 * (2 << (packed & 7)) if packed & 0x80 else 0

    position = 13 + palette_size(data[10])
    has_image = False
    while position < len(data):
        block = data[position]
        position += 1
        if block == 0x3B:
            return has_image
        if block == 0x21:
            if position >= len(data):
                return False
            position += 1  # Extension label; its contents use sub-blocks.
        elif block == 0x2C:
            if position + 9 > len(data):
                return False
            position += 9 + palette_size(data[position + 8])
            position += 1  # LZW minimum code size, before data sub-blocks.
            if position >= len(data) or data[position] == 0:
                return False
            has_image = True
        else:
            return False
        next_position = _gif_sub_blocks_end(data, position)
        if next_position is None:
            return False
        position = next_position
    return False


def _webp_has_complete_chunks(data: bytes | bytearray) -> bool:
    end = int.from_bytes(data[4:8], "little") + 8
    if end < 20 or end > len(data) or end % 2:
        return False
    position = 12
    has_image_data = False
    while position + 8 <= end:
        chunk_type = data[position : position + 4]
        size = int.from_bytes(data[position + 4 : position + 8], "little")
        if size and chunk_type in (b"VP8 ", b"VP8L", b"ANMF"):
            has_image_data = True
        position += 8 + size + size % 2
    return has_image_data and position == end


def validate_image_bytes(data: bytes, *, max_bytes: int = MAX_IMAGE_BYTES) -> str:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise MediaError("unavailable")
    if len(data) > max_bytes:
        raise MediaError("too_large")
    if data[:4].lower() == b"wxgf" or data.lstrip()[:1] == b"<":
        raise MediaError("unsupported_format")
    if data.startswith(b"\xff\xd8\xff"):
        if len(data) < 12 or not _jpeg_has_end_marker(data):
            raise MediaError("unavailable")
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if (
            len(data) < 33
            or data[12:16] != b"IHDR"
            or int.from_bytes(data[16:20], "big") <= 0
            or int.from_bytes(data[20:24], "big") <= 0
            or not _png_has_end_chunk(data)
        ):
            raise MediaError("unavailable")
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        if (
            len(data) < 14
            or int.from_bytes(data[6:8], "little") <= 0
            or int.from_bytes(data[8:10], "little") <= 0
            or not _gif_has_trailer(data)
        ):
            raise MediaError("unavailable")
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        if data[12:16] not in (b"VP8 ", b"VP8L", b"VP8X") or not _webp_has_complete_chunks(data):
            raise MediaError("unavailable")
        return "image/webp"
    if data.startswith((b"\x89PNG", b"GIF8")):
        raise MediaError("unavailable")
    raise MediaError("unsupported_format")


def _group_qr_png(data: bytes, content_type: str, max_bytes: int) -> bytes:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            if max(image.size) > 4096:
                raise ValueError
            if content_type == "image/png":
                image.verify()
                return data
            # GIF replies can be sent as stickers by the normal image pipeline.
            frame = image.convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(frame, mask=frame.getchannel("A"))
            output = io.BytesIO()
            background.save(output, format="PNG")
            if output.tell() > max_bytes:
                raise ValueError
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise NativeAPIError(502) from None


def _normalize_streaming_wav(data: bytes) -> bytes:
    """Rewrite placeholder RIFF/data chunk sizes so the daemon can parse streaming WAV."""
    if not (data.startswith(b"RIFF") and data[8:12] == b"WAVE"):
        return data
    total = len(data)
    if int.from_bytes(data[4:8], "little") + 8 <= total:
        return data
    out = bytearray(data)
    out[4:8] = (total - 8).to_bytes(4, "little")
    index = 12
    while index + 8 <= total:
        chunk_id = bytes(out[index : index + 4])
        chunk_size = int.from_bytes(out[index + 4 : index + 8], "little")
        available = total - index - 8
        if chunk_id == b"data":
            out[index + 4 : index + 8] = available.to_bytes(4, "little")
            break
        if chunk_size > available:
            break
        index += 8 + chunk_size + (chunk_size & 1)
    return bytes(out)


def validate_voice_bytes(data: bytes, *, normal: bool = False) -> str:
    """Check containers; Native owns decoding and duration checks for compressed audio."""
    if not data:
        raise MediaError("unavailable", media_kind="voice")
    if len(data) > MAX_VOICE_BYTES:
        raise MediaError("too_large", media_kind="voice")
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        if normal and int.from_bytes(data[4:8], "little") + 8 > len(data):
            raise MediaError("unavailable", media_kind="voice")
        try:
            with wave.open(io.BytesIO(data)) as audio:
                declared_frames, rate = audio.getnframes(), audio.getframerate()
                channels, width = audio.getnchannels(), audio.getsampwidth()
                if not rate or not channels or not width:
                    raise MediaError("unavailable", media_kind="voice")
                pcm = audio.readframes(len(data))
                if normal and len(pcm) != declared_frames * channels * width:
                    raise MediaError("unavailable", media_kind="voice")
                frames = len(pcm) // (channels * width)
                if not frames or len(pcm) % (channels * width):
                    raise MediaError("unavailable", media_kind="voice")
                if frames > rate * (60 if normal else MAX_VOICE_SECONDS):
                    raise MediaError("too_large", media_kind="voice")
                if normal and (channels, width, rate) != (1, 2, 16000):
                    raise MediaError("unsupported_format", media_kind="voice")
            return "audio/wav"
        except wave.Error as error:
            if not normal and str(error).startswith("unknown format:"):
                # Float/compressed WAV from TTS is valid input to Native's FFmpeg
                # path even when Python's PCM-only reader cannot open it.
                return "audio/wav"
            raise MediaError("unsupported_format", media_kind="voice") from None
        except EOFError:
            raise MediaError("unsupported_format", media_kind="voice") from None
    if not normal:
        if data.startswith((b"#!SILK_V3", b"\x02#!SILK_V3")):
            return "audio/silk"
        if data.startswith(b"fLaC"):
            return "audio/flac"
        if data.startswith(b"OggS"):
            return "audio/ogg"
        if len(data) > 2 and data[0] == 0xFF and data[1] & 0xF6 == 0xF0:
            return "audio/aac"
        if data.startswith(b"ID3") or (
            len(data) > 2
            and data[0] == 0xFF
            and data[1] & 0xE0 == 0xE0
            and data[1] & 6 != 0
            and data[1] & 0x18 != 8
        ):
            return "audio/mpeg"
        if data[4:8] == b"ftyp":
            return "audio/mp4"
        if data.startswith(b"\x1aE\xdf\xa3"):
            return "audio/webm"
    raise MediaError("unsupported_format", media_kind="voice")


def _public_media_address(host: str) -> None:
    address = ipaddress.ip_address(host)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if not address.is_global or address.is_multicast or address.is_unspecified:
        raise ValueError("媒体 URL 只允许公网地址")


class _PublicMediaResolver(aiohttp.abc.AbstractResolver):
    """Validate the actual connector DNS answers, avoiding a second DNS lookup."""

    def __init__(self):
        self.resolver = aiohttp.resolver.DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        results = await self.resolver.resolve(host, port, family)
        if not results:
            raise ValueError("媒体 URL 无可用公网地址")
        for result in results:
            _public_media_address(result["host"])
        return results

    async def close(self):
        await self.resolver.close()


async def load_outgoing_image(image) -> tuple[bytes, str]:
    return await _load_outgoing_media(
        image.url or image.file or image.path, kind="image", max_bytes=MAX_IMAGE_BYTES
    )


async def _outgoing_media_reference(
    file: str | None, url: str | None, path: str | None
) -> str | None:
    for candidate in (file, url, path):
        if not isinstance(candidate, str) or not candidate:
            continue
        if candidate.startswith(("file:", "http:", "https:", "base64://", "data:", "\\\\", "//")):
            return candidate
        try:
            if len(candidate) < 4096 and await asyncio.to_thread(Path(candidate).is_file):
                return candidate
        except OSError:
            pass
    return file or url or path


async def load_outgoing_voice(record) -> tuple[bytes, str]:
    # Native owns decoding, duration and SILK conversion for TTS output.
    source = await _outgoing_media_reference(record.file, record.url, record.path)
    return await _load_outgoing_media(source, kind="voice", max_bytes=MAX_VOICE_BYTES)


def _video_content_type(data: bytes) -> str:
    """Check top-level MP4/MOV boxes. Native probes and decodes the streams."""
    offset = 0
    has_movie = has_media = False
    content_type = None
    for _ in range(65536):
        remaining = len(data) - offset
        if remaining < 8:
            break
        header = 8
        size = int.from_bytes(data[offset : offset + 4])
        box = data[offset + 4 : offset + 8]
        if size == 1:
            header = 16
            size = int.from_bytes(data[offset + 8 : offset + header])
        elif size == 0:
            size = remaining
        if not header <= size <= remaining:
            break
        if box == b"ftyp":
            payload = size - header
            if content_type or payload < 8 or payload % 4:
                break
            brand = data[offset + header : offset + header + 4]
            if brand == b"qt  ":
                content_type = "video/quicktime"
            elif brand in {
                b"mp41",
                b"mp42",
                b"avc1",
                b"av01",
                b"hvc1",
                b"hev1",
                b"3gp4",
                b"3gp5",
                b"M4V ",
                b"MSNV",
                b"dash",
            } or (re.fullmatch(rb"iso[2-9a-cm]", brand)):
                content_type = "video/mp4"
            else:
                break
        elif box == b"moov":
            has_movie = size > header
        elif box == b"mdat":
            has_media |= size > header
        offset += size
    if offset == len(data) and has_movie and has_media:
        return content_type or "video/quicktime"
    raise ValueError("发送视频校验失败：仅支持有效的 MP4 或 MOV 容器")


async def _load_outgoing_media(source, *, kind: str, max_bytes: int) -> tuple[bytes, str]:
    """Resolve standard media references with bounded local and public URL reads."""
    label, mime_group, validate = {
        "image": ("图片", "image", validate_image_bytes),
        "voice": ("语音", "audio", validate_voice_bytes),
        "video": ("视频", "video", _video_content_type),
    }[kind]
    if not isinstance(source, str) or not source:
        raise ValueError(f"{label}来源为空")
    try:
        if source.lower().startswith(("http:", "https:")):
            total_seconds = VIDEO_TRANSFER_TIMEOUT if kind == "video" else 15
            data = await _download_public_media(
                source, max_bytes=max_bytes, total_seconds=total_seconds
            )
        elif source.startswith(("base64://", "data:")):
            if source.startswith("data:"):
                header, separator, encoded = source.partition(",")
                if (
                    not separator
                    or not header.lower().startswith(f"data:{mime_group}/")
                    or not header.lower().endswith(";base64")
                ):
                    raise ValueError("媒体 data URI 必须使用匹配的 MIME 和 base64")
            else:
                encoded = source[len("base64://") :]
            data = _decode_media_base64(encoded, max_bytes=max_bytes)
        else:
            if source.lower().startswith("file:"):
                uri = urlsplit(source)
                if uri.netloc or uri.query or uri.fragment:
                    raise ValueError("不支持网络媒体路径")
                source = url2pathname(uri.path)
            elif "://" in source:
                raise ValueError("媒体 URL 只支持 HTTP(S)")
            if source.startswith(("\\\\", "//")):
                raise ValueError("不支持网络媒体路径")
            path = Path(source)
            # AstrBot also accepts legacy bare base64; prefer an existing local path.
            try:
                local_file = len(source) < 4096 and await asyncio.to_thread(path.is_file)
            except OSError:
                local_file = False  # Long bare base64 can exceed an OS filename limit.
            if local_file:
                data = await asyncio.to_thread(_read_media_file, path, max_bytes)
            else:
                data = _decode_media_base64(source, max_bytes=max_bytes)
        if len(data) > max_bytes:
            raise ValueError(f"发送媒体超过大小限制 ({max_bytes} bytes)")
        return bytes(data), validate(data)
    except MediaError as error:
        raise ValueError(f"发送{label}校验失败：{error.reason}") from None
    except (OSError, aiohttp.ClientError, TimeoutError, binascii.Error):
        raise ValueError(f"发送{label}读取失败或超时，未提交发送") from None


def _decode_media_base64(encoded: str, *, max_bytes: int) -> bytes:
    if len(encoded) > ((max_bytes + 2) // 3) * 4 + 1024:
        raise ValueError(f"发送媒体超过大小限制 ({max_bytes} bytes)")
    compact = "".join(encoded.split())
    return base64.b64decode(compact + "=" * (-len(compact) % 4), validate=True)


def _read_media_file(path: Path, max_bytes: int) -> bytes:
    if path.stat().st_size > max_bytes:
        raise ValueError(f"发送媒体超过大小限制 ({max_bytes} bytes)")
    with path.open("rb") as stream:
        return stream.read(max_bytes + 1)


async def _download_public_media(url: str, *, max_bytes: int, total_seconds: float) -> bytes:
    resolver = _PublicMediaResolver()
    try:
        async with (
            aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False),
                timeout=aiohttp.ClientTimeout(total=total_seconds, connect=5, sock_read=5),
                trust_env=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                auto_decompress=False,
            ) as session,
            asyncio.timeout(total_seconds),
        ):
            for redirects in range(4):
                parsed = urlsplit(url)
                if (
                    parsed.scheme not in {"http", "https"}
                    or not parsed.hostname
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.port not in {None, 80, 443}
                    or "\\" in url
                    or any(ord(char) < 33 or ord(char) == 127 for char in url)
                ):
                    raise ValueError("媒体 URL 协议、端口或格式不允许")
                try:
                    ipaddress.ip_address(parsed.hostname)
                except ValueError:
                    pass  # Hostnames are checked by the connector's resolver.
                else:
                    _public_media_address(parsed.hostname)
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location")
                        if redirects == 3 or not location:
                            raise ValueError("媒体 URL 重定向过多或无效")
                        url = urljoin(url, location)
                        continue
                    if response.status != 200:
                        raise ValueError("媒体 URL 下载失败")
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise ValueError("媒体 URL 不支持压缩传输")
                    if response.content_length is not None and response.content_length > max_bytes:
                        raise ValueError(f"发送媒体超过大小限制 ({max_bytes} bytes)")
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        if len(data) + len(chunk) > max_bytes:
                            raise ValueError(f"发送媒体超过大小限制 ({max_bytes} bytes)")
                        data.extend(chunk)
                    return bytes(data)
    finally:
        await resolver.close()


class NativeCAError(ValueError):
    """Invalid Native HTTPS trust configuration."""


def _native_ssl_context(value: str) -> ssl.SSLContext:
    begin, end = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
    try:
        if begin not in value:
            return ssl.create_default_context(cafile=value)
        # Single-line forms may collapse PEM line breaks into spaces.
        blocks = []
        while value:
            body, marker, rest = value.partition(end)
            if not marker or not body.startswith(begin):
                raise ValueError
            encoded = "".join(body[len(begin) :].split())
            if not encoded:
                raise ValueError
            der = base64.b64decode(encoded, validate=True)
            blocks.append(ssl.DER_cert_to_PEM_cert(der))
            value = rest.strip()
        return ssl.create_default_context(cadata="".join(blocks))
    except (OSError, ValueError):
        raise NativeCAError("ca_cert 无效，请检查 PEM 证书内容或证书文件路径及权限") from None


class NativeClient:
    def __init__(
        self,
        api_url: str,
        account_id: str,
        token: str,
        *,
        request_timeout: float = 15,
        send_timeout: float = 65,
        media_timeout: float = MEDIA_DOWNLOAD_TIMEOUT,
        poll_interval: float = 0.25,
        idle_timeout: float = 45,
        voice_send_timeout: float = VOICE_SEND_TIMEOUT,
        video_send_timeout: float = VIDEO_SEND_TIMEOUT,
        video_max_mb: int = DEFAULT_VIDEO_MAX_MB,
        ca_cert: str = "",
    ):
        self.api_url = api_url
        self.account_id = account_id
        self.prefix = f"/accounts/{quote(account_id, safe='')}"
        self._token = token
        self.ca_cert = ca_cert.strip()
        self.request_timeout = request_timeout
        self.send_timeout, self.poll_interval = send_timeout, poll_interval
        self.media_timeout = media_timeout
        self.voice_send_timeout = voice_send_timeout
        self.video_send_timeout = video_send_timeout
        self.video_max_bytes = video_max_mb * 1024 * 1024
        self.idle_timeout = idle_timeout
        self.native_version: tuple[int, int, int] | None = None
        self._session: aiohttp.ClientSession | None = None

    @classmethod
    def from_config(cls, cfg: NativeConfig, token: str, **kwargs):
        """Single mapping from robot config to transport settings for all call sites."""
        return cls(cfg.api_url, cfg.account_id, token, ca_cert=cfg.ca_cert, **kwargs)

    async def __aenter__(self):
        await self.open()
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def open(self):
        if self.closed:
            connector = None
            if self.ca_cert and urlsplit(self.api_url).scheme == "https":
                context = await asyncio.to_thread(_native_ssl_context, self.ca_cert)
                if not self.closed:
                    return
                connector = aiohttp.TCPConnector(ssl=context)
            self._session = aiohttp.ClientSession(
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=aiohttp.ClientTimeout(total=self.request_timeout),
                trust_env=False,  # Native commonly lives on a private Docker network.
                cookie_jar=aiohttp.DummyCookieJar(),
                connector=connector,
            )

    @property
    def closed(self):
        return self._session is None or self._session.closed

    async def close(self):
        if self._session:
            await self._session.close()

    async def _read_json(self, response, *, max_bytes: int = _MAX_JSON_BYTES) -> dict:
        data = bytearray()
        async for part in response.content.iter_chunked(16384):
            data.extend(part)
            if len(data) > max_bytes:
                raise _OversizedJSON(502)
        try:
            value = json.loads(data)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, UnicodeDecodeError):
            raise NativeAPIError(502) from None

    async def _raise_for_status(self, response) -> None:
        if 200 <= response.status < 300:
            return
        # Never include a server body, URL or underlying exception in logs.
        default_code = (
            "event_cursor_expired"
            if response.status == 410
            else "image_size_limit"
            if response.status == 413
            else "request_failed"
        )
        code = default_code
        error = None
        try:
            body = await self._read_json(response)
            error = body.get("error")
            if isinstance(error, dict) and isinstance(error.get("code"), str):
                code = error["code"]
        except (NativeAPIError, aiohttp.ClientError, TimeoutError, OSError):
            pass  # Preserve the HTTP status even when its error body is unusable.
        if code not in _SAFE_CODES:
            code = default_code
        if response.status == 502 and code == "article_unavailable":
            raise ArticleUnavailable(error.get("reason"), error.get("upstreamStatus"))
        raise NativeAPIError(response.status, code)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        expected_status=None,
        max_json_bytes: int = _MAX_JSON_BYTES,
        **kwargs,
    ) -> dict:
        if self.closed:
            raise NativeAPIError(0)
        try:
            async with self._session.request(
                method, self.api_url + path, allow_redirects=False, **kwargs
            ) as response:
                await self._raise_for_status(response)
                if expected_status is not None and response.status != expected_status:
                    raise NativeAPIError(502)
                return await self._read_json(response, max_bytes=max_json_bytes)
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise NativeAPIError(0, "timeout") from None

    async def _profile_request(self, method, suffix="", **kwargs):
        value = await self._request(
            method, self.prefix + "/profile" + suffix, expected_status=200, **kwargs
        )
        if value.get("accountId") != self.account_id or not isinstance(value.get("nickname"), str):
            raise NativeAPIError(502)
        return value

    async def own_profile(self, *, refresh=False):
        return await self._profile_request("GET", params={"refresh": "true"} if refresh else {})

    async def update_profile(self, fields):
        return await self._profile_request("PATCH", json=fields)

    async def upload_profile_image(self, kind, data):
        if kind not in ("avatar", "cover"):
            raise ValueError
        mime = validate_image_bytes(data, max_bytes=10 * 1024 * 1024)
        return await self._profile_request(
            "PUT", "/" + kind, headers={"Content-Type": mime}, data=data
        )

    async def profile_image(self, kind, *, reset=False):
        if kind not in ("avatar", "cover", "qr-code") or (reset and kind != "qr-code"):
            raise ValueError
        url = self.api_url + self.prefix + "/profile/" + kind + ("/reset" if reset else "")
        return await self._account_image(url, reset)

    async def contact_avatar(self, username):
        url = self.api_url + self.prefix + "/avatars/" + quote(username, safe="")
        return await self._account_image(url, False)

    async def refresh_contact_avatar(self, username):
        path = self.prefix + "/avatars/" + quote(username, safe="") + "/refresh"
        return await self._request("POST", path)

    async def _account_image(self, url, reset):
        if self.closed:
            raise NativeAPIError(0)
        try:
            async with self._session.request(
                "POST" if reset else "GET", url, allow_redirects=False
            ) as response:
                await self._raise_for_status(response)
                data = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise MediaError("too_large")
                if validate_image_bytes(data) != response.content_type:
                    raise MediaError("unsupported_format")
                return bytes(data)
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise NativeAPIError(0, "timeout") from None

    async def accounts(self):
        return await self._request("GET", "/accounts")

    async def status(self):
        info = await self._request("GET", "/status")
        identity = info.get("version")
        version = identity.get("version") if isinstance(identity, dict) else identity
        match = (
            re.fullmatch(r"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?:[-+].+)?", version)
            if isinstance(version, str)
            else None
        )
        self.native_version = (
            (int(match[1]), int(match[2]), int(match[3])) if match is not None else None
        )
        return info

    async def account(self):
        return await self._request("GET", self.prefix)

    async def create_account(self):
        value = await self._request(
            "POST", "/accounts", expected_status=201, json={"id": self.account_id}
        )
        if value.get("id") != self.account_id:
            raise NativeAPIError(502)

    async def remove_account(self):
        value = await self._request(
            "DELETE", self.prefix, expected_status=200, json={"confirmAccountId": self.account_id}
        )
        if (
            value.get("accountId") != self.account_id
            or value.get("removed") is not True
            or value.get("filesRetained") is not True
        ):
            raise NativeAPIError(502)

    def _login_operation(self, value, operation_id=None):
        result = value.get("result")
        if (
            not isinstance(value.get("id"), str)
            or not value["id"]
            or (operation_id is not None and value["id"] != operation_id)
            or value.get("accountId") != self.account_id
            or value.get("kind") != "login"
            or not isinstance(value.get("state"), str)
            or value.get("state")
            not in {
                "starting",
                "resuming",
                "authenticating",
                "queued",
                "running",
                "awaiting_scan",
                "awaiting_approval",
                "succeeded",
                "expired",
                "failed",
                "rejected",
                "cancelled",
                "needs_login",
                "needs_review",
            }
            or not isinstance(value.get("createdAt"), str)
            or not isinstance(value.get("updatedAt"), str)
            or not isinstance(result, dict)
            or type(result.get("qrAvailable", False)) is not bool
        ):
            raise NativeAPIError(502)
        generation = result.get("qrGeneration")
        if generation is not None and (type(generation) is not int or generation < 0):
            raise NativeAPIError(502)
        if result.get("qrAvailable") and (generation is None or generation < 1):
            raise NativeAPIError(502)
        return value

    async def start_logout(self, key):
        value = await self._request(
            "POST",
            self.prefix + "/logout",
            expected_status=202,
            headers={"Idempotency-Key": key},
        )
        return self._logout_operation(value)

    async def logout_status(self, operation_id):
        value = await self._request(
            "GET",
            self.prefix + "/account-operations/" + quote(operation_id, safe=""),
            expected_status=200,
        )
        return self._logout_operation(value, operation_id)

    def _logout_operation(self, value, operation_id=None):
        if (
            not isinstance(value.get("id"), str)
            or value["id"] in ("", ".", "..")
            or (operation_id is not None and value["id"] != operation_id)
            or value.get("accountId") != self.account_id
            or value.get("kind") != "logout"
            or value.get("state")
            not in ("queued", "submitting", "succeeded", "failed", "needs_review")
        ):
            raise NativeAPIError(502)
        return value

    async def start_login(self, key, *, force_qr=False):
        value = await self._request(
            "POST",
            self.prefix + "/auth/login",
            expected_status=202,
            headers={"Idempotency-Key": key},
            json={
                "strategy": "qr" if force_qr else "auto",
                "allowQr": True,
                "forceQr": force_qr,
                "timeoutSeconds": 900,
                "qrRefresh": {"mode": "auto", "maxRefreshes": 3},
            },
        )
        return self._login_operation(value)

    async def cancel_login(self, operation_id):
        value = await self._request(
            "DELETE",
            self.prefix + "/account-operations/" + quote(operation_id, safe=""),
            expected_status=200,
        )
        return self._login_operation(value, operation_id)

    async def login_status(self, operation_id):
        value = await self._request(
            "GET",
            self.prefix + "/operations/" + quote(operation_id, safe=""),
            expected_status=200,
        )
        return self._login_operation(value, operation_id)

    async def login_qr(self, operation_id, generation):
        if type(generation) is not int or generation < 1 or self.closed:
            raise NativeAPIError(502)
        try:
            async with self._session.get(
                self.api_url
                + self.prefix
                + "/operations/"
                + quote(operation_id, safe="")
                + "/qr",
                params={"generation": str(generation)},
                allow_redirects=False,
            ) as response:
                await self._raise_for_status(response)
                if response.status != 200 or response.content_type != "image/png":
                    raise NativeAPIError(502)
                data = bytearray()
                async for part in response.content.iter_chunked(16384):
                    data.extend(part)
                    if len(data) > 1024 * 1024:
                        raise NativeAPIError(502)
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise NativeAPIError(502)
                from PIL import Image

                try:
                    with Image.open(io.BytesIO(data)) as image:
                        if image.format != "PNG" or max(image.size) > 4096:
                            raise ValueError
                        image.verify()
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    raise NativeAPIError(502) from None
                return bytes(data)
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise NativeAPIError(0, "timeout") from None

    async def message(self, message_id: str):
        return await self._request(
            "GET",
            self.prefix + "/messages/" + quote(message_id, safe=""),
            max_json_bytes=_MAX_MESSAGE_JSON_BYTES,
        )

    async def message_article(self, message_id: str, *, item: int = 0):
        try:
            return await self._request(
                "GET",
                self.prefix + "/messages/" + quote(message_id, safe="") + "/article",
                params={"item": str(item)} if item else None,
                max_json_bytes=_MAX_MESSAGE_JSON_BYTES,
            )
        except _OversizedJSON:
            raise NativeAPIError(502, "article_response_too_large") from None

    async def messages(self, thread: str, *, limit: int, cursor: str = "", query: str = ""):
        params = {"limit": str(limit)}
        if cursor:
            params["cursor"] = cursor
        if query:
            params["query"] = query
        return await self._request(
            "GET",
            self.prefix + "/threads/" + quote(thread, safe="") + "/messages",
            params=params,
            max_json_bytes=_MAX_MESSAGE_PAGE_JSON_BYTES,
        )

    async def group(self, thread: str):
        return await self._request("GET", self.prefix + "/groups/" + quote(thread, safe=""))

    async def refresh_group(self, thread, *, members=False):
        path = self.prefix + "/groups/" + quote(thread, safe="")
        return await self._request(
            "POST", path + ("/members/refresh" if members else "/refresh"), json={}
        )

    async def change_group_member(self, thread, username, key, *, remove=False):
        return await self._request(
            "DELETE" if remove else "POST",
            self.prefix + "/groups/" + quote(thread, safe="") + "/members",
            json={"members": [username]},
            headers={"Idempotency-Key": key},
        )

    async def thread_pin(self, thread, pinned=None):
        path = self.prefix + "/threads/" + quote(thread, safe="")
        if pinned is not None:
            return await self._request("PUT", path + "/pin", json={"pinned": pinned})
        data = await self._request("GET", path)
        if data.get("id") != thread or data.get("accountId") != self.account_id:
            raise NativeAPIError(502)
        return data.get("pinned")

    async def search_groups(self, search: str, *, limit: int, cursor: str = ""):
        params = {"limit": str(limit), "search": search}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", self.prefix + "/groups", params=params)

    async def group_qr(self, thread: str):
        path = self.prefix + "/groups/" + quote(thread, safe="") + "/qr-code"
        max_bytes = 1024 * 1024
        data, content_type = await self._download_content(path, max_bytes=max_bytes)
        if (
            content_type not in {"image/png", "image/jpeg", "image/gif"}
            or validate_image_bytes(data, max_bytes=max_bytes) != content_type
        ):
            raise NativeAPIError(502)
        return await asyncio.to_thread(_group_qr_png, data, content_type, max_bytes)

    async def group_members(self, thread: str, *, limit: int, cursor: str = "", search: str = ""):
        params = {"limit": str(limit)}
        if cursor:
            params["cursor"] = cursor
        if search:
            params["search"] = search
        return await self._request(
            "GET", self.prefix + "/groups/" + quote(thread, safe="") + "/members", params=params
        )

    async def set_group_administrator(self, thread, username, enabled):
        path = (
            self.prefix
            + "/groups/"
            + quote(thread, safe="")
            + "/administrators/"
            + quote(username, safe="")
        )
        return await self._request("PUT" if enabled else "DELETE", path, expected_status=200)

    async def set_join_approval(self, thread, required):
        return await self._request(
            "PUT",
            self.prefix + "/groups/" + quote(thread, safe="") + "/join-approval",
            json={"required": required},
            expected_status=200,
        )

    async def group_pins(self, thread):
        return await self._request(
            "GET", self.prefix + "/groups/" + quote(thread, safe="") + "/pins"
        )

    async def pin_message(self, thread, message_id):
        return await self._request(
            "POST",
            self.prefix + "/groups/" + quote(thread, safe="") + "/pins",
            json={"messageId": message_id, "replaceEarliest": False},
            expected_status=200,
        )

    async def unpin_message(self, thread, pin_id):
        return await self._request(
            "DELETE",
            self.prefix + "/groups/" + quote(thread, safe="") + f"/pins/{pin_id}",
            expected_status=200,
        )

    async def group_member(self, thread: str, username: str):
        return await self._request(
            "GET",
            self.prefix
            + "/groups/"
            + quote(thread, safe="")
            + "/members/"
            + quote(username, safe=""),
        )

    async def set_my_group_name(self, thread: str, name: str, key: str):
        return await self._request(
            "PUT",
            self.prefix + "/groups/" + quote(thread, safe="") + "/my-name",
            json={"displayName": name},
            headers={"Idempotency-Key": key},
        )

    async def rename_group(self, thread: str, name: str, key: str):
        return await self._request(
            "PATCH",
            self.prefix + "/groups/" + quote(thread, safe=""),
            json={"name": name},
            headers={"Idempotency-Key": key},
        )

    async def set_group_setting(self, thread: str, **setting):
        return await self._request(
            "PATCH", self.prefix + "/groups/" + quote(thread, safe=""), json=setting
        )

    async def publish_group_announcement(self, thread: str, text: str, key: str):
        return await self._request(
            "PUT",
            self.prefix + "/groups/" + quote(thread, safe="") + "/announcement",
            json={"text": text},
            headers={"Idempotency-Key": key},
        )

    async def clear_group_announcement(self, thread: str):
        return await self._request(
            "DELETE", self.prefix + "/groups/" + quote(thread, safe="") + "/announcement"
        )

    async def operation(self, operation_id: str):
        return await self._request(
            "GET", self.prefix + "/operations/" + quote(operation_id, safe="")
        )

    async def add_favorite_note(self, note: dict):
        return await self._request(
            "POST",
            self.prefix + "/favorites",
            json={"note": note},
            timeout=aiohttp.ClientTimeout(total=self.media_timeout),
        )

    async def search_favorite_notes(self, query, starred, limit, cursor):
        params = {"type": "note", "search": query, "limit": str(limit)}
        if starred is not None:
            params["starred"] = "true" if starred else "false"
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", self.prefix + "/favorites", params=params)

    async def favorite_note(self, favorite_id: int) -> dict:
        return await self._request("GET", f"{self.prefix}/favorites/{favorite_id}")

    async def _favorite_asset(self, path, favorite_id, item_id, kind, asset_id=None):
        items = (await self._request("GET", path + "/media")).get("items")
        if not isinstance(items, list) or len(items) > 16:
            raise MediaError("unavailable")
        matches = [
            item
            for item in items
            if isinstance(item, dict)
            and item.get("accountId") == self.account_id
            and type(item.get("favoriteId")) is int
            and item["favoriteId"] == favorite_id
            and item.get("itemId") == item_id
            and item.get("kind") == kind
            and item.get("variant") == "original"
            and isinstance(item.get("id"), str)
            and 0 < len(item["id"]) <= 512
            and (asset_id is None or item["id"] == asset_id)
        ]
        if len(matches) != 1:
            raise MediaError("unavailable")
        return matches[0]

    async def favorite_attachment(
        self, favorite_id: int, item_id: str, kind: str, *, max_bytes: int
    ):
        path = f"{self.prefix}/favorites/{favorite_id}/items/{quote(item_id, safe='')}"
        async with asyncio.timeout(self.media_timeout):
            asset = await self._favorite_asset(path, favorite_id, item_id, kind)
            asset_id = asset["id"]
            if any(
                type(asset.get(field)) is int and asset[field] > max_bytes
                for field in ("byteLength", "advertisedByteLength")
            ):
                raise MediaError("too_large")
            state = asset.get("state")
            if state == "pending" or (
                state in ("failed", "cancelled") and asset.get("retryable") is True
            ):
                job = await self._request(
                    "POST",
                    path + "/media-transfers",
                    expected_status=202,
                    json={"assetId": asset_id, "quality": "original"},
                )
                await self._poll_media_job(
                    job.get("id"),
                    message_id=None,
                    initial=job,
                    asset_id=asset_id,
                    item_id=item_id,
                )
                asset = await self._favorite_asset(path, favorite_id, item_id, kind, asset_id)
            size, sha = asset.get("byteLength"), asset.get("sha256")
            if (
                asset.get("state") != "available"
                or type(size) is not int
                or not 0 < size <= max_bytes
                or not isinstance(sha, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", sha) is None
            ):
                raise MediaError("unavailable")
            data, content_type = await self.media_content(asset_id, max_bytes=max_bytes)
            if len(data) != size or hashlib.sha256(data).hexdigest() != sha.lower():
                raise MediaError("unavailable")
            return data, content_type, asset.get("filename")

    async def post_moment(self, body: dict, key: str) -> dict:
        return await self._request(
            "POST",
            self.prefix + "/moments",
            expected_status=202,
            json=body,
            headers={"Idempotency-Key": key},
        )

    async def moment_post_operation(self, operation_id: str) -> dict:
        return await self._request(
            "GET", self.prefix + "/account-operations/" + quote(operation_id, safe="")
        )

    async def delete_moment(self, moment_id: str) -> dict:
        return await self._request("DELETE", self.prefix + "/moments/" + quote(moment_id, safe=""))

    async def recall_message(self, message_id: str, server_id: str, key: str):
        return await self._request(
            "POST",
            self.prefix + "/messages/" + quote(message_id, safe="") + "/recall",
            json={"serverId": server_id},
            headers={"Idempotency-Key": key},
        )

    async def group_mutation_by_key(self, key: str):
        return await self._request(
            "GET", self.prefix + "/group-mutations/by-idempotency-key", params={"key": key}
        )

    async def search_contact(self, query: str, *, group_id: str = ""):
        body = {"query": query}
        if group_id:
            body["groupId"] = group_id
        return await self._request("POST", self.prefix + "/search/contacts", json=body)

    async def contacts(self, *, limit, relation, search="", cursor=""):
        params = {"limit": str(limit), "relation": relation}
        if search:
            params["search"] = search
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", self.prefix + "/contacts", params=params)

    async def contact(self, username: str):
        return await self._request("GET", self.prefix + "/contacts/" + quote(username, safe=""))

    async def refresh_contact(self, username: str):
        path = self.prefix + "/contacts/" + quote(username, safe="") + "/refresh"
        return await self._request("POST", path)

    async def contact_labels(self):
        return await self._request("GET", self.prefix + "/contact-labels")

    async def refresh_contact_labels(self):
        return await self._request("POST", self.prefix + "/contact-labels/refresh")

    async def change_contact_label(self, method: str, label_id: int | None, name: str | None):
        path = self.prefix + "/contact-labels"
        if label_id is not None:
            path += "/" + str(label_id)
        return await self._request(method, path, **({"json": {"name": name}} if name else {}))

    async def set_contact_labels(
        self, username: str, label_ids: list[int], version: str, key: str | None
    ):
        return await self.patch_contact(username, {"labelIds": label_ids}, version, key)

    async def patch_contact(self, username, changes, version, key=None):
        return await self._request(
            "PATCH",
            self.prefix + "/contacts/" + quote(username, safe=""),
            json={**changes, "expectedVersion": version},
            **({"headers": {"Idempotency-Key": key}} if key is not None else {}),
        )

    async def delete_contact(self, username):
        return await self._request("DELETE", self.prefix + "/contacts/" + quote(username, safe=""))

    async def contact_requests(
        self, *, cursor="", search="", direction="incoming", actionable=True, limit=100
    ):
        params = {"direction": direction, "limit": str(limit)}
        if actionable:
            params["actionable"] = "true"
        if cursor:
            params["cursor"] = cursor
        if search:
            params["search"] = search
        return await self._request("GET", self.prefix + "/contact-requests", params=params)

    async def contact_request(self, request_id: str):
        return await self._request(
            "GET", self.prefix + "/contact-requests/" + quote(request_id, safe="")
        )

    async def delete_contact_request(self, request_id, version):
        return await self._request(
            "DELETE",
            self.prefix + "/contact-requests/" + quote(request_id, safe=""),
            json={"expectedVersion": version},
        )

    async def send_contact_request(self, recipient_ref: str, message: str, key: str, privacy=None):
        return await self._request(
            "POST",
            self.prefix + "/contact-requests",
            json={
                "recipientRef": recipient_ref,
                "message": message,
                **({"privacy": privacy} if privacy else {}),
            },
            headers={"Idempotency-Key": key},
        )

    async def accept_contact_request(self, request_id: str, version: str, key: str, privacy=None):
        return await self._request(
            "POST",
            self.prefix + "/contact-requests/" + quote(request_id, safe="") + "/accept",
            json={"expectedVersion": version, **({"privacy": privacy} if privacy else {})},
            headers={"Idempotency-Key": key},
        )

    async def contact_mutation_by_key(self, key: str):
        return await self._request(
            "GET", self.prefix + "/contact-mutations/by-idempotency-key", params={"key": key}
        )

    def _message_media_path(self, message_id: str, item_id: str | None) -> str:
        path = self.prefix + "/messages/" + quote(message_id, safe="")
        if item_id is not None:
            if not FORWARDED_ITEM_ID.fullmatch(item_id):
                raise NativeAPIError(400)
            path += "/items/" + quote(item_id, safe="")
        return path

    async def media_assets(self, message_id: str, *, item_id: str | None = None) -> dict:
        return await self._request("GET", self._message_media_path(message_id, item_id) + "/media")

    async def sticker_assets(self, message_id: str, *, quoted: bool = True) -> list[dict]:
        return await self._load_assets(message_id, "sticker", quoted=quoted)

    async def sticker_content(self, asset: dict, *, original=False) -> bytes:
        """Read only authenticated Native content, verifying its advertised identity."""
        if asset.get("state") != "available":
            reason = {
                "expired": "expired",
                "unsupported": "unsupported_format",
                "recalled": "recalled",
            }.get(asset.get("state"), "unavailable")
            raise MediaError(reason)
        preview = asset.get("preview")
        use_preview = not original and isinstance(preview, dict)
        if use_preview and preview.get("sourceSha256") != asset.get("sha256"):
            raise MediaError("unavailable")
        metadata = preview if use_preview else asset
        if original and (
            asset.get("variant") != "original"
            or _effective_variant(asset) != "original"
            or asset.get("contentType") == "image/x-wxgf"
        ):
            raise MediaError("unsupported_format")
        size, sha = metadata.get("byteLength"), metadata.get("sha256")
        if (
            type(size) is not int
            or size <= 0
            or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", sha)
        ):
            raise MediaError("unavailable")
        if size > MAX_IMAGE_BYTES:
            raise MediaError("too_large")
        data, _ = await self.media_content(asset["id"], preview=use_preview)
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha.lower():
            if use_preview:
                raise StickerPreviewMismatch()
            raise MediaError("unavailable")
        validate_image_bytes(data)
        return data

    async def transfer_media(
        self,
        message_id: str,
        quality: str = "original",
        *,
        asset_id: str | None = None,
        key: str | None = None,
        item_id: str | None = None,
    ) -> dict:
        logger.debug(
            "WeChat Native 请求媒体传输：message=%s quality=%s asset=%s",
            message_id,
            quality,
            asset_id,
        )
        payload = {"messageId": message_id, "quality": quality}
        if asset_id is not None:
            payload["assetId"] = asset_id
        try:
            return await self._request(
                "POST",
                self._message_media_path(message_id, item_id) + "/media-transfers",
                json=payload,
                **({"headers": {"Idempotency-Key": key}} if key else {}),
            )
        except NativeAPIError as error:
            logger.warning(
                "WeChat Native 媒体传输请求失败：message=%s http_status=%s code=%s",
                message_id,
                error.status,
                error.code,
            )
            raise

    async def job(self, job_id: str) -> dict:
        return await self._request("GET", self.prefix + "/jobs/" + quote(job_id, safe=""))

    async def custom_stickers(self):
        return await self._request("GET", self.prefix + "/custom-stickers")

    async def custom_sticker(self, sticker_id):
        return await self._request(
            "GET", self.prefix + "/custom-stickers/" + quote(sticker_id, safe="")
        )

    async def sticker_packs(self):
        return await self._request(
            "GET", self.prefix + "/sticker-packs", params={"membership": "added"}
        )

    async def pack_stickers(self, pack_id):
        return await self._request(
            "GET", self.prefix + "/sticker-packs/" + quote(pack_id, safe="") + "/stickers"
        )

    async def download_sticker_pack(self, pack_id, key):
        return await self._request(
            "POST",
            self.prefix + "/sticker-downloads",
            json={"packId": pack_id},
            headers={"Idempotency-Key": key},
            expected_status=202,
        )

    async def sync_stickers(self, key):
        return await self._request(
            "POST",
            self.prefix + "/sticker-syncs",
            json={"scope": "all"},
            headers={"Idempotency-Key": key},
            expected_status=202,
        )

    async def media_content(
        self,
        asset_id: str,
        *,
        preview: bool = False,
        max_bytes: int = MAX_IMAGE_BYTES,
    ) -> tuple[bytes, str]:
        path = self.prefix + "/media/" + quote(asset_id, safe="") + "/content"
        params = {"representation": "preview"} if preview else None
        return await self._download_content(path, params=params, max_bytes=max_bytes)

    async def _download_content(
        self, path, *, max_bytes, params=None, sink=None, guard=None, total_seconds=None
    ):
        if self.closed:
            raise NativeAPIError(0)
        try:
            async with self._session.get(
                self.api_url + path,
                params=params,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(
                    total=(total_seconds if total_seconds is not None else self.media_timeout)
                    if sink
                    else self.request_timeout
                ),
            ) as response:
                await self._raise_for_status(response)
                raw_length = response.headers.get("Content-Length")
                expected_length = None
                if raw_length is not None:
                    if not raw_length.strip().isdigit():
                        response.close()
                        raise NativeAPIError(502)
                    expected_length = int(raw_length)
                    if expected_length > max_bytes:
                        response.close()
                        raise MediaError("too_large")
                data = bytearray()
                count = 0
                chunk_size = max(1, min(65536, max_bytes + 1))
                async for chunk in response.content.iter_chunked(chunk_size):
                    if count + len(chunk) > max_bytes:
                        response.close()
                        raise MediaError("too_large")
                    count += len(chunk)
                    if sink is None:
                        data.extend(chunk)
                    else:
                        _check_guard(guard)
                        await asyncio.to_thread(sink.write, chunk)
                if expected_length is not None and count != expected_length:
                    raise MediaError("unavailable")
                return bytes(data), response.content_type or "application/octet-stream"
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise NativeAPIError(0, "timeout") from None

    async def _load_image_assets(
        self, message_id: str, *, quoted: bool, guard=None, item_id: str | None = None
    ) -> list[dict]:
        return await self._load_assets(
            message_id, "image", quoted=quoted, guard=guard, item_id=item_id
        )

    async def _load_assets(
        self,
        message_id: str,
        kind: str,
        *,
        quoted: bool,
        guard=None,
        allow_empty: bool = False,
        item_id: str | None = None,
    ) -> list[dict]:
        _check_guard(guard)
        media_label = {
            "video": "视频",
            "file": "PDF",
            "voice": "语音",
            "image": "图片",
            "sticker": "表情",
        }.get(kind, "媒体")
        media_kind = (
            "pdf" if kind == "file" else kind if kind in {"voice", "image", "sticker"} else "image"
        )
        logger.debug(
            "WeChat Native 查询%s资产：message=%s quoted=%s", media_label, message_id, quoted
        )
        try:
            body = await self.media_assets(message_id, item_id=item_id)
        except NativeAPIError as error:
            if item_id is None and quoted and error.status == 409 and (
                error.code == "media_metadata_invalid"
            ):
                raise QuotedMediaMetadataError() from None
            logger.warning(
                "WeChat Native %s资产查询失败：message=%s http_status=%s code=%s",
                media_label,
                message_id,
                error.status,
                error.code,
            )
            raise _map_media_code(
                error.code, quoted=quoted, status=error.status, media_kind=media_kind
            ) from None
        _check_guard(guard)
        items = body.get("items")
        if not isinstance(items, list):
            logger.warning("WeChat Native %s资产响应格式无效：message=%s", media_label, message_id)
            raise MediaError("unavailable", media_kind=media_kind)
        logger.debug(
            "WeChat Native %s资产查询完成：message=%s count=%s", media_label, message_id, len(items)
        )
        allowed_sources = (None, "quote") if quoted else (None, "message")
        matched = []
        for item in items:
            if (
                not isinstance(item, dict)
                or item.get("accountId") != self.account_id
                or item.get("messageId") != message_id
                or item.get("itemId") != item_id
                or not isinstance(item.get("id"), str)
                or not item["id"]
            ):
                logger.warning(
                    "WeChat Native %s资产身份不匹配：message=%s", media_label, message_id
                )
                raise MediaError("unavailable", media_kind=media_kind)
            if item.get("kind") != kind or item.get("source") not in allowed_sources:
                continue
            reason = item.get("reason")
            logger.debug(
                "WeChat Native %s资产：message=%s asset=%s variant=%s actual_variant=%s "
                "state=%s content_type=%s bytes=%s code=%s",
                media_label,
                message_id,
                item["id"],
                item.get("variant"),
                item.get("actualVariant"),
                item.get("state"),
                item.get("contentType"),
                item.get("byteLength"),
                reason if isinstance(reason, str) and reason in _SAFE_CODES else None,
            )
            if item.get("state") == "recalled" or item.get("reason") == "message_recalled":
                raise MediaError("recalled", media_kind=media_kind)
            matched.append(item)
        if not matched and not allow_empty:
            logger.warning(
                "WeChat Native 未找到匹配的%s资产：message=%s quoted=%s",
                media_label,
                message_id,
                quoted,
            )
            raise MediaError("expired" if quoted else "unavailable", media_kind=media_kind)
        return matched

    async def _poll_media_job(
        self,
        job_id: str | None,
        *,
        message_id: str | None,
        initial: dict | None = None,
        asset_id: str | None = None,
        quoted: bool = False,
        guard=None,
        item_id: str | None = None,
    ) -> dict:
        if not isinstance(job_id, str) or not job_id:
            raise MediaError("unavailable")
        current = initial
        last_state = None
        while True:
            _check_guard(guard)
            if current is None:
                try:
                    current = await self.job(job_id)
                except NativeAPIError as error:
                    retryable = error.status in {0, 408, 429} or 500 <= error.status < 600
                    (logger.debug if retryable else logger.warning)(
                        "WeChat Native 媒体任务查询失败：message=%s job=%s http_status=%s code=%s",
                        message_id,
                        job_id,
                        error.status,
                        error.code,
                    )
                    if retryable:
                        await asyncio.sleep(self.poll_interval)
                        continue
                    raise _map_media_code(error.code, quoted=quoted, status=error.status) from None
                _check_guard(guard)
            if (
                not isinstance(current, dict)
                or current.get("id") != job_id
                or current.get("accountId") != self.account_id
                or current.get("kind") not in {None, "download", "media"}
                or (current.get("messageId") is not None and current.get("messageId") != message_id)
                or (
                    item_id is not None
                    and (
                        current.get("assetId") != asset_id
                        or current.get("itemId", item_id) != item_id
                    )
                )
                or (
                    asset_id is not None
                    and current.get("assetId") is not None
                    and current.get("assetId") != asset_id
                )
            ):
                logger.warning(
                    "WeChat Native 媒体任务身份不匹配：message=%s job=%s", message_id, job_id
                )
                raise MediaError("unavailable")
            state = current.get("state")
            if state != last_state:
                logger.debug(
                    "WeChat Native 媒体任务状态：message=%s job=%s state=%s",
                    message_id,
                    job_id,
                    state,
                )
                last_state = state
            if state in {"available", "completed", "succeeded"}:
                return current
            if isinstance(state, str) and state in {
                "failed",
                "partial",
                "cancelled",
                "interrupted",
                "expired",
                "recalled",
                "needs_review",
            }:
                if state == "recalled":
                    raise MediaError("recalled")
                if state == "expired":
                    raise MediaError("expired")
                code = _extract_job_error_code(current)
                logger.warning(
                    "WeChat Native 媒体任务失败：message=%s job=%s code=%s",
                    message_id,
                    job_id,
                    code if code in _SAFE_CODES else "request_failed",
                )
                raise _map_media_code(code, quoted=quoted)
            if not isinstance(state, str) or state not in {"queued", "running", "pending"}:
                raise MediaError("unavailable")
            current = None
            await asyncio.sleep(self.poll_interval)

    async def _download_validated_asset(
        self, asset: dict, *, max_bytes: int, quoted: bool, guard=None
    ) -> bytes:
        _check_guard(guard)
        is_wxgf = (
            asset.get("contentType") == "image/x-wxgf"
            or str(asset.get("format", "")).lower() == "wxgf"
        )
        if is_wxgf:
            preview = asset.get("preview")
            if preview is True or asset.get("previewAvailable") is True:
                preview_meta = {}
            elif isinstance(preview, dict):
                preview_meta = preview
            else:
                raise MediaError("unsupported_format")
            if preview_meta.get("state") in {"unavailable", "unsupported", "failed"}:
                raise MediaError("unsupported_format")
            preview_type = preview_meta.get("contentType")
            if preview_type not in {None, "image/jpeg", "image/png", "image/webp", "image/gif"}:
                raise MediaError("unsupported_format")
            preview_len = preview_meta.get("byteLength")
            if isinstance(preview_len, int):
                if preview_len <= 0:
                    raise MediaError("unsupported_format")
                if preview_len > max_bytes:
                    raise MediaError("too_large")
            try:
                data, _ = await self.media_content(asset["id"], preview=True, max_bytes=max_bytes)
            except NativeAPIError as error:
                logger.warning(
                    "WeChat Native 图片预览下载失败：asset=%s http_status=%s code=%s",
                    asset["id"],
                    error.status,
                    error.code,
                )
                raise _map_media_code(error.code, quoted=quoted, status=error.status) from None
            _check_guard(guard)
            if isinstance(preview_len, int) and len(data) != preview_len:
                logger.warning(
                    "WeChat Native 图片预览长度不匹配：asset=%s expected=%s actual=%s",
                    asset["id"],
                    preview_len,
                    len(data),
                )
                raise MediaError("unavailable")
            preview_sha = preview_meta.get("sha256")
            if (
                isinstance(preview_sha, str)
                and preview_sha
                and hashlib.sha256(data).hexdigest().lower() != preview_sha.lower()
            ):
                logger.warning("WeChat Native 图片预览散列校验失败：asset=%s", asset["id"])
                raise MediaError("unavailable")
        else:
            byte_len = asset.get("byteLength")
            if isinstance(byte_len, int):
                if byte_len <= 0:
                    raise MediaError("unavailable")
                if byte_len > max_bytes:
                    raise MediaError("too_large")
            adv_len = asset.get("advertisedByteLength")
            if isinstance(adv_len, int) and adv_len > max_bytes:
                raise MediaError("too_large")
            try:
                data, _ = await self.media_content(asset["id"], preview=False, max_bytes=max_bytes)
            except NativeAPIError as error:
                logger.warning(
                    "WeChat Native 图片内容下载失败：asset=%s http_status=%s code=%s",
                    asset["id"],
                    error.status,
                    error.code,
                )
                raise _map_media_code(error.code, quoted=quoted, status=error.status) from None
            _check_guard(guard)
            if isinstance(byte_len, int) and len(data) != byte_len:
                logger.warning(
                    "WeChat Native 图片内容长度不匹配：asset=%s expected=%s actual=%s",
                    asset["id"],
                    byte_len,
                    len(data),
                )
                raise MediaError("unavailable")
            sha = asset.get("sha256")
            if (
                isinstance(sha, str)
                and sha
                and hashlib.sha256(data).hexdigest().lower() != sha.lower()
            ):
                logger.warning("WeChat Native 图片内容散列校验失败：asset=%s", asset["id"])
                raise MediaError("unavailable")
        try:
            content_type = validate_image_bytes(data, max_bytes=max_bytes)
        except MediaError as error:
            logger.warning(
                "WeChat Native 图片格式校验失败：asset=%s bytes=%s reason=%s",
                asset["id"],
                len(data),
                error.reason,
            )
            raise
        logger.debug(
            "WeChat Native 图片校验通过：asset=%s content_type=%s bytes=%s",
            asset["id"],
            content_type,
            len(data),
        )
        return data

    async def fetch_link_thumbnail(self, message_id: str, *, guard=None) -> bytes | None:
        max_bytes = 8 * 1024 * 1024  # Native's link-thumbnail limit.
        assets = await self._load_assets(
            message_id, "image", quoted=False, guard=guard, allow_empty=True
        )
        asset = next((item for item in assets if item.get("variant") == "thumbnail"), None)
        if asset is None:
            return None
        state = asset.get("state")
        if state != "available":
            if not isinstance(state, str) or state in _NON_TRANSFERABLE_STATES:
                return None
            if any(
                type(asset.get(field)) is int and asset[field] > max_bytes
                for field in ("byteLength", "advertisedByteLength")
            ):
                return None
            try:
                job = await self.transfer_media(message_id, "thumbnail", asset_id=asset["id"])
            except NativeAPIError as error:
                raise _map_media_code(error.code, status=error.status) from None
            await self._poll_media_job(
                job.get("id"), message_id=message_id, initial=job, asset_id=asset["id"], guard=guard
            )
            asset_id = asset["id"]
            refreshed = await self._load_assets(
                message_id, "image", quoted=False, guard=guard, allow_empty=True
            )
            asset = next(
                (
                    item
                    for item in refreshed
                    if item["id"] == asset_id
                    and item.get("variant") == "thumbnail"
                    and item.get("state") == "available"
                ),
                None,
            )
        if asset is None:
            return None
        return await self._download_validated_asset(
            asset, max_bytes=max_bytes, quoted=False, guard=guard
        )

    async def fetch_image(
        self,
        message_id: str,
        *,
        quoted: bool = False,
        max_bytes: int = MAX_IMAGE_BYTES,
        guard=None,
        item_id: str | None = None,
        required_variant: str | None = None,
    ) -> bytes:
        preferred = {required_variant} if required_variant else {"original", "standard"}

        async def load_assets():
            assets = await self._load_image_assets(
                message_id, quoted=quoted, guard=guard, item_id=item_id
            )
            if required_variant is None:
                return assets
            # Apply the same policy after transfer: Native can return a lower actualVariant.
            return [
                asset
                for asset in assets
                if asset.get("variant") in _VARIANT_RANK
                and _effective_variant(asset) == required_variant
                and _VARIANT_RANK[asset["variant"]] <= _VARIANT_RANK[required_variant]
                and asset.get("contentType") != "image/x-wxgf"
                and str(asset.get("format", "")).lower() != "wxgf"
            ]

        try:
            async with asyncio.timeout(self.media_timeout):
                assets = await load_assets()
                errors: list[MediaError] = []
                tried_ids: set[str] = set()

                high_available = sorted(
                    (
                        a
                        for a in assets
                        if a.get("state") == "available"
                        and _effective_variant(a) in preferred
                    ),
                    key=lambda a: _VARIANT_RANK.get(_effective_variant(a), 99),
                )
                for asset in high_available:
                    tried_ids.add(asset["id"])
                    try:
                        return await self._download_validated_asset(
                            asset, max_bytes=max_bytes, quoted=quoted, guard=guard
                        )
                    except MediaError as error:
                        if error.reason in {"recalled", "missing_scope"}:
                            raise
                        errors.append(error)

                if not high_available:
                    transfer_candidates = sorted(
                        (
                            a
                            for a in assets
                            if a.get("variant") in {"original", "standard"}
                            and a.get("state") not in _NON_TRANSFERABLE_STATES
                        ),
                        key=lambda a: _VARIANT_RANK.get(a.get("variant", ""), 99),
                    )
                    if item_id is not None or not transfer_candidates and not any(
                        a.get("variant") in {"original", "standard"} for a in assets
                    ):
                        transfer_candidates.extend(
                            a
                            for a in assets
                            if a.get("variant") == "thumbnail"
                            and a.get("state") not in _NON_TRANSFERABLE_STATES
                        )
                        if not transfer_candidates and not quoted and item_id is None:
                            transfer_candidates = [
                                {"id": None, "variant": required_variant or "original"}
                            ]
                    for candidate in transfer_candidates:
                        size = (
                            candidate.get("byteLength")
                            if isinstance(candidate.get("byteLength"), int)
                            else candidate.get("advertisedByteLength")
                        )
                        if isinstance(size, int) and size > max_bytes:
                            errors.append(MediaError("too_large"))
                            continue
                        active_job = candidate.get("job")
                        active_job_id = (
                            candidate.get("jobId")
                            or candidate.get("activeJobId")
                            or (active_job.get("id") if isinstance(active_job, dict) else None)
                        )
                        try:
                            if isinstance(active_job_id, str) and active_job_id:
                                logger.debug(
                                    "WeChat Native 复用媒体任务：message=%s job=%s",
                                    message_id,
                                    active_job_id,
                                )
                                await self._poll_media_job(
                                    active_job_id,
                                    message_id=message_id,
                                    initial=active_job if isinstance(active_job, dict) else None,
                                    asset_id=candidate.get("id"),
                                    quoted=quoted,
                                    guard=guard,
                                    item_id=item_id,
                                )
                            else:
                                _check_guard(guard)
                                try:
                                    job = await self.transfer_media(
                                        message_id,
                                        required_variant or candidate.get("variant") or "original",
                                        asset_id=candidate["id"] if item_id is not None else None,
                                        item_id=item_id,
                                    )
                                except NativeAPIError as error:
                                    raise _map_media_code(
                                        error.code, quoted=quoted, status=error.status
                                    ) from None
                                _check_guard(guard)
                                await self._poll_media_job(
                                    job.get("id"),
                                    message_id=message_id,
                                    initial=job,
                                    asset_id=candidate.get("id"),
                                    quoted=quoted,
                                    guard=guard,
                                    item_id=item_id,
                                )
                            assets = await load_assets()
                            refreshed_high = sorted(
                                (
                                    a
                                    for a in assets
                                    if a.get("state") == "available"
                                    and _effective_variant(a) in preferred
                                    and a["id"] not in tried_ids
                                ),
                                key=lambda a: _VARIANT_RANK.get(_effective_variant(a), 99),
                            )
                            for asset in refreshed_high:
                                tried_ids.add(asset["id"])
                                try:
                                    return await self._download_validated_asset(
                                        asset, max_bytes=max_bytes, quoted=quoted, guard=guard
                                    )
                                except MediaError as error:
                                    if error.reason in {"recalled", "missing_scope"}:
                                        raise
                                    errors.append(error)
                        except MediaError as error:
                            if error.reason in {"recalled", "missing_scope"}:
                                raise
                            if required_variant is None:
                                logger.warning(
                                    "WeChat Native 高清传输失败，尝试回退：message=%s reason=%s",
                                    message_id,
                                    error.reason,
                                )
                            errors.append(error)
                        break

                fallbacks = sorted(
                    (
                        a
                        for a in assets
                        if a.get("state") == "available" and a["id"] not in tried_ids
                    ),
                    key=lambda a: _VARIANT_RANK.get(_effective_variant(a), 99),
                )
                for asset in fallbacks:
                    tried_ids.add(asset["id"])
                    try:
                        return await self._download_validated_asset(
                            asset, max_bytes=max_bytes, quoted=quoted, guard=guard
                        )
                    except MediaError as error:
                        if error.reason in {"recalled", "missing_scope"}:
                            raise
                        errors.append(error)

                reasons = {e.reason for e in errors}
                for asset in assets:
                    state = asset.get("state")
                    code = asset.get("reason") or asset.get("errorCode")
                    if state == "recalled" or code == "message_recalled":
                        reasons.add("recalled")
                    elif state == "expired" or code == "media_expired":
                        reasons.add("expired")
                    elif state == "unsupported" or (
                        isinstance(code, str)
                        and _map_media_code(code, quoted=quoted).reason == "unsupported_format"
                    ):
                        reasons.add("unsupported_format")
                    elif isinstance(code, str):
                        reasons.add(_map_media_code(code, quoted=quoted).reason)
                for priority in (
                    "recalled",
                    "missing_scope",
                    "too_large",
                    "expired",
                    "unsupported_format",
                ):
                    if priority in reasons:
                        raise MediaError(priority)
                raise MediaError("unavailable")
        except TimeoutError:
            logger.warning(
                "WeChat Native 图片读取超时：message=%s timeout_seconds=%s",
                message_id,
                self.media_timeout,
            )
            raise MediaError("unavailable") from None

    async def fetch_pdf(
        self,
        message_id: str,
        *,
        max_bytes: int = MAX_PDF_BYTES,
        guard=None,
        item_id: str | None = None,
        item_filename: str | None = None,
    ) -> tuple[bytes, str]:
        """Download a validated PDF attachment as ``(bytes, filename)``; memory only."""
        try:
            async with asyncio.timeout(self.media_timeout):
                return await self._fetch_pdf(
                    message_id,
                    max_bytes=max_bytes,
                    guard=guard,
                    item_id=item_id,
                    item_filename=item_filename,
                )
        except TimeoutError:
            logger.warning(
                "WeChat Native PDF 读取超时：message=%s timeout_seconds=%s",
                message_id,
                self.media_timeout,
            )
            raise MediaError("unavailable", media_kind="pdf") from None
        except MediaError as error:
            if error.media_kind == "pdf":
                raise
            raise MediaError(error.reason, media_kind="pdf") from None

    async def _load_pdf_assets(
        self,
        message_id: str,
        guard=None,
        *,
        item_id: str | None = None,
        item_filename: str | None = None,
    ) -> list[dict]:
        assets = await self._load_assets(
            message_id, "file", quoted=False, guard=guard, item_id=item_id
        )
        pdfs = []
        for asset in assets:
            if _effective_variant(asset) not in {"original", ""}:
                continue
            filename = asset.get("filename")
            if item_id is not None and is_pdf_filename(item_filename):
                bare = filename.strip() if isinstance(filename, str) else filename
                if bare not in (None, item_filename, item_filename[:-4]):
                    continue
                asset = {**asset, "filename": item_filename}
            if is_pdf_filename(asset.get("filename")):
                pdfs.append(asset)
        if not pdfs:
            # Native exposes the attachment's name only through its media asset.
            raise MediaError("not_pdf", media_kind="pdf")
        return pdfs

    async def _ready_file(self, assets, message_id, max_bytes, guard, item_id, reload_assets):
        asset = assets[0]
        state = asset.get("state")
        size = asset.get("byteLength")
        if not isinstance(size, int):
            size = asset.get("advertisedByteLength")
        if isinstance(size, int) and size > max_bytes:
            advertised = asset.get("advertisedByteLength")
            raise MediaError(
                "too_large",
                media_kind="pdf",
                byte_size=max(size, advertised) if isinstance(advertised, int) else size,
            )
        if state != "available":
            if state in {"expired", "recalled", "unsupported", "unavailable", "failed"}:
                reason = {
                    "expired": "expired",
                    "recalled": "recalled",
                    "unsupported": "unsupported_format",
                }.get(state)
                raise MediaError(reason or "unavailable", media_kind="pdf")
            job = asset.get("job")
            job_id = (
                asset.get("jobId")
                or asset.get("activeJobId")
                or (job.get("id") if isinstance(job, dict) else None)
            )
            initial = job if isinstance(job, dict) else None
            if not isinstance(job_id, str) or not job_id:
                _check_guard(guard)
                try:
                    initial = await self.transfer_media(
                        message_id,
                        asset["variant"] if asset.get("kind") == "video" else "original",
                        asset_id=asset["id"]
                        if item_id is not None or asset.get("kind") == "video"
                        else None,
                        item_id=item_id,
                    )
                except NativeAPIError as error:
                    raise _map_media_code(
                        error.code, status=error.status, media_kind="pdf"
                    ) from None
                job_id = initial.get("id")
            _check_guard(guard)
            await self._poll_media_job(
                job_id,
                message_id=message_id,
                initial=initial,
                asset_id=asset["id"],
                guard=guard,
                item_id=item_id,
            )
            refreshed = await reload_assets()
            asset = next((a for a in refreshed if a.get("state") == "available"), None)
            if asset is None:
                raise MediaError("unavailable", media_kind="pdf")
        byte_len = asset.get("byteLength")
        if isinstance(byte_len, int) and byte_len <= 0:
            raise MediaError("unavailable", media_kind="pdf")
        adv_len = asset.get("advertisedByteLength")
        size = max((n for n in (byte_len, adv_len) if isinstance(n, int)), default=0)
        if size > max_bytes:
            raise MediaError("too_large", media_kind="pdf", byte_size=size)
        _check_guard(guard)
        return asset

    async def fetch_file(self, message_id, dest_path, *, max_bytes, guard=None, video=False):
        timeout = self.video_send_timeout if video else self.media_timeout

        if video:

            def select_variant(items, variant):
                candidates = [
                    a
                    for a in items
                    if a.get("variant") == variant
                    and _effective_variant(a) in ("original", "normal")
                    and a.get("state") not in _NON_TRANSFERABLE_STATES - {"available"}
                ]
                if len(candidates) > 1:
                    raise MediaError("unavailable")
                return candidates

            initial_items = await self._load_assets(message_id, "video", quoted=False, guard=guard)
            asset = None
            last_error = None
            for variant in ("original", "normal"):
                candidates = select_variant(initial_items, variant)
                if not candidates:
                    continue

                async def reload_variant(v=variant):
                    items = await self._load_assets(message_id, "video", quoted=False, guard=guard)
                    refreshed = select_variant(items, v)
                    if not refreshed:
                        raise MediaError("unavailable")
                    return refreshed

                try:
                    async with asyncio.timeout(timeout):
                        candidate = await self._ready_file(
                            candidates, message_id, max_bytes, guard, None, reload_variant
                        )
                    path = self.prefix + "/media/" + quote(candidate["id"], safe="") + "/content"
                    with dest_path.open("wb") as out:
                        await self._download_content(
                            path, max_bytes=max_bytes, sink=out, guard=guard, total_seconds=timeout
                        )
                    _check_guard(guard)
                    if candidate.get("byteLength") not in (None, dest_path.stat().st_size):
                        raise MediaError("unavailable")
                    asset = candidate
                    break
                except MediaError as error:
                    if error.reason == "recalled":
                        raise
                    last_error = error
                    dest_path.write_bytes(b"")
                except NativeAPIError as error:
                    if (
                        error.status in (401, 403)
                        or error.code == "message_recalled"
                        or (error.status == 410 and error.code != "event_cursor_expired")
                    ):
                        raise
                    last_error = error
                    dest_path.write_bytes(b"")
            if asset is None:
                raise last_error or MediaError("unavailable")

            def video_suffix():
                if not dest_path.stat().st_size:
                    raise MediaError("unavailable")
                with (
                    dest_path.open("rb") as source,
                    mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data,
                ):
                    return "mp4" if _video_content_type(data) == "video/mp4" else "mov"

            return (
                await asyncio.to_thread(video_suffix),
                asset.get("sha256"),
                _effective_variant(asset),
            )

        async def load():
            items = await self._load_assets(message_id, "file", quoted=False, guard=guard)
            originals = [a for a in items if _effective_variant(a) in ("original", "")]
            if len(originals) != 1:
                raise MediaError("unavailable")
            return originals

        async with asyncio.timeout(timeout):
            asset = await self._ready_file(await load(), message_id, max_bytes, guard, None, load)
        path = self.prefix + "/media/" + quote(asset["id"], safe="") + "/content"
        try:
            with dest_path.open("wb") as out:
                await self._download_content(
                    path, max_bytes=max_bytes, sink=out, guard=guard, total_seconds=timeout
                )
        except NativeAPIError as error:
            raise _map_media_code(error.code, status=error.status) from None
        _check_guard(guard)
        if asset.get("byteLength") not in (None, dest_path.stat().st_size):
            raise MediaError("unavailable")
        return asset["filename"], asset.get("sha256"), None

    async def file_limit(self):
        caps = await self._request("GET", self.prefix + "/capabilities")
        limits = caps.get("mediaSendMaxBytes")
        size = limits.get("file") if isinstance(limits, dict) else None
        upload = caps.get("mediaUploadMaxBytes")
        if (
            "file" not in (caps.get("mediaKinds") or [])
            or type(size) is not int
            or type(upload) is not int
            or min(size, upload) <= 0
        ):
            raise ValueError("Native 未提供文件发送能力")
        return min(size, upload)

    async def send_file(
        self, thread, path, item, key, *, before_send, record_job, record_chunks, image_quality
    ):
        ext = item["ext"]
        if ext in {"jpg", "jpeg", "png", "gif", "webp"}:
            kind, limit = "image", MAX_IMAGE_BYTES
        elif ext in {"wav", "mp3", "m4a", "ogg", "aac", "flac", "silk"}:
            kind, limit = "voice", MAX_VOICE_BYTES
        elif ext in {"mp4", "mov"}:
            kind = "video"
            try:
                limit = await self._video_limit()
            except NativeAPIError as error:
                raise ValueError("未能确认视频发送能力") from error
        else:
            kind = "file"

        if kind != "file":
            data, mime = await _load_outgoing_media(str(path), kind=kind, max_bytes=limit)
            digest = await asyncio.to_thread(hashlib.sha256, data)
            if digest.hexdigest() != item["sha256"]:
                raise ValueError("附件原件校验失败")
            await before_send()
            callbacks = dict(record_job=record_job, before_send=before_send)
            if kind == "image":
                return await self.send_image(
                    thread, data, mime, key, image_quality=image_quality, **callbacks
                )
            if kind == "voice":
                return await self.send_voice(
                    thread, data, mime, key, record_chunks=record_chunks, **callbacks
                )
            return await self.send_video(thread, data, mime, key, **callbacks)

        try:
            if item["byte_size"] > await self.file_limit():
                raise ValueError("文件超限")
            await before_send()
            with path.open("rb") as stream:
                source = await self._upload_source(
                    stream,
                    item["mime_type"],
                    item["filename"],
                    key,
                    expected=item,
                    upload_seconds=VIDEO_TRANSFER_TIMEOUT,
                )
        except (NativeAPIError, SendError, OSError) as error:
            # No /sends request has been submitted at this point.
            raise ValueError("附件上传未完成") from error
        return await self._send_media(
            thread,
            b"",
            item["mime_type"],
            key,
            kind="file",
            filename=item["filename"],
            source=source,
            record_job=record_job,
            before_send=before_send,
        )

    async def _fetch_pdf(
        self,
        message_id: str,
        *,
        max_bytes: int,
        guard=None,
        item_id: str | None = None,
        item_filename: str | None = None,
    ) -> tuple[bytes, str]:
        async def load():
            return await self._load_pdf_assets(
                message_id, guard, item_id=item_id, item_filename=item_filename
            )

        asset = await self._ready_file(await load(), message_id, max_bytes, guard, item_id, load)
        byte_len = asset.get("byteLength")
        try:
            data, _ = await self.media_content(asset["id"], preview=False, max_bytes=max_bytes)
        except NativeAPIError as error:
            logger.warning(
                "WeChat Native PDF 内容下载失败：asset=%s http_status=%s code=%s",
                asset["id"],
                error.status,
                error.code,
            )
            raise _map_media_code(error.code, status=error.status, media_kind="pdf") from None
        except MediaError as error:
            raise MediaError(error.reason, media_kind="pdf") from None
        _check_guard(guard)
        if isinstance(byte_len, int) and len(data) != byte_len:
            raise MediaError("unavailable", media_kind="pdf")
        sha = asset.get("sha256")
        if isinstance(sha, str) and sha and hashlib.sha256(data).hexdigest().lower() != sha.lower():
            logger.warning("WeChat Native PDF 内容散列校验失败：asset=%s", asset["id"])
            raise MediaError("unavailable", media_kind="pdf")
        validate_pdf_bytes(data, max_bytes=max_bytes)
        logger.debug("WeChat Native PDF 下载完成：asset=%s bytes=%s", asset["id"], len(data))
        return data, asset["filename"].strip()

    async def voice_transcript(self, original) -> str | None:
        """Return a usable transcript, or None if transcription is unavailable."""
        if (self.native_version or ()) < (4, 15, 0):
            return None

        def text(reply):
            if isinstance(reply, dict) and reply.get("status") == "done":
                value = reply.get("text")
                if isinstance(value, str) and value.strip() and len(value) <= 16384:
                    return value.strip()
            return None

        if saved := text(original.get("transcript")):
            return saved
        try:
            reply = await self._request(
                "POST",
                self.prefix + "/messages/" + quote(original["id"], safe="") + "/transcript",
                expected_status=200,
            )
        except NativeAPIError as error:
            if error.status == 410 or error.code == "message_recalled":
                raise MediaError("recalled", media_kind="voice") from None
            if error.code in {"media_identity_unavailable", "media_source_changed"}:
                raise MediaError("identity_changed", media_kind="voice") from None
            return None
        return text(reply)

    async def fetch_voice(
        self, message_id: str, *, max_bytes: int = MAX_VOICE_BYTES, guard=None
    ) -> bytes:
        """Request Native's decoded normal WAV; never pass raw SILK to AstrBot ASR."""
        limit = min(max_bytes, MAX_VOICE_BYTES)
        try:
            async with asyncio.timeout(self.media_timeout):
                assets = await self._load_assets(message_id, "voice", quoted=False, guard=guard)
                normal = [a for a in assets if _effective_variant(a) == "normal"]
                if not normal:
                    raise MediaError("unsupported_format", media_kind="voice")
                asset = next((a for a in normal if a.get("state") == "available"), normal[0])
                if asset.get("state") != "available":
                    state = asset.get("state")
                    if state in {"expired", "recalled", "unsupported", "unavailable", "failed"}:
                        reason = {
                            "expired": "expired",
                            "recalled": "recalled",
                            "unsupported": "unsupported_format",
                        }.get(state, "unavailable")
                        raise MediaError(reason, media_kind="voice")
                    if state not in {"pending", "queued", "running", "advertised", "remote"}:
                        raise MediaError("unavailable", media_kind="voice")
                    initial = None
                    job_id = asset.get("jobId")
                    if not isinstance(job_id, str) or not job_id:
                        _check_guard(guard)
                        initial = await self.transfer_media(
                            message_id, "normal", asset_id=asset["id"]
                        )
                        job_id = initial.get("id")
                    await self._poll_media_job(
                        job_id,
                        message_id=message_id,
                        initial=initial,
                        asset_id=asset["id"],
                        guard=guard,
                    )
                    refreshed = await self._load_assets(
                        message_id, "voice", quoted=False, guard=guard
                    )
                    current = next(
                        (
                            a
                            for a in refreshed
                            if a["id"] == asset["id"]
                            and _effective_variant(a) == "normal"
                            and a.get("state") == "available"
                        ),
                        None,
                    )
                    if current is None:
                        raise MediaError("unavailable", media_kind="voice")
                    asset = current
                size = asset.get("byteLength")
                sha = asset.get("sha256")
                if (
                    type(size) is not int
                    or size <= 0
                    or not isinstance(sha, str)
                    or not re.fullmatch(r"[a-fA-F0-9]{64}", sha)
                ):
                    raise MediaError("unavailable", media_kind="voice")
                if size > limit:
                    raise MediaError("too_large", media_kind="voice")
                _check_guard(guard)
                data, content_type = await self.media_content(asset["id"], max_bytes=limit)
                _check_guard(guard)
                if len(data) != size or hashlib.sha256(data).hexdigest().lower() != sha.lower():
                    raise MediaError("unavailable", media_kind="voice")
                if content_type not in {"audio/wav", "audio/x-wav", "application/octet-stream"}:
                    raise MediaError("unsupported_format", media_kind="voice")
                validate_voice_bytes(data, normal=True)
                return data
        except NativeAPIError as error:
            raise _map_media_code(error.code, status=error.status, media_kind="voice") from None
        except MediaError as error:
            raise MediaError(error.reason, media_kind="voice") from None
        except TimeoutError:
            raise MediaError("unavailable", media_kind="voice") from None

    async def send(self, send_id: str):
        return await self._request("GET", self.prefix + "/sends/" + quote(send_id, safe=""))

    async def send_by_key(self, key: str):
        try:
            return await self._request(
                "GET", self.prefix + "/sends/by-idempotency-key", params={"key": key}
            )
        except NativeAPIError as error:
            if error.code == "idempotency_key_expired":
                logger.warning("WeChat Native 发送回查键已过期，结果待核查：code=%s", error.code)
            raise

    async def _submit_send(self, payload: dict, key: str) -> dict:
        try:
            return await self._request(
                "POST", self.prefix + "/sends", json=payload, headers={"Idempotency-Key": key}
            )
        except NativeAPIError as error:
            if 400 <= error.status < 500 and error.status not in {408, 429}:
                raise
            try:
                return await self.send_by_key(key)
            except NativeAPIError:
                raise SendError("submission_unknown", key) from None

    async def send_sticker(self, thread, source, key, *, record_job):
        value = await self._submit_send(
            {"kind": "sticker", "threadId": thread, "source": source}, key
        )
        return await self.sticker_send_receipt(thread, key, initial=value, record_job=record_job)

    async def send_contact_card(self, thread: str, contact_id: str, key: str) -> dict:
        value = await self._submit_send(
            {"kind": "contact_card", "threadId": thread, "contactId": contact_id}, key
        )
        return await self._await_send_receipt(thread, key, value)

    async def send_location(self, thread: str, card: dict, key: str) -> dict:
        value = await self._submit_send({**card, "kind": "location", "threadId": thread}, key)
        return await self._await_send_receipt(thread, key, value)

    async def send_music_card(self, thread: str, card: dict, key: str) -> dict:
        value = await self._submit_send({**card, "kind": "music", "threadId": thread}, key)
        return await self._await_send_receipt(thread, key, value)

    async def send_pat(
        self, thread: str, user_id: str, key: str, *, reference_message_id: str | None = None
    ) -> dict:
        payload = {"kind": "pat", "threadId": thread, "userId": user_id}
        if reference_message_id is not None:
            payload["referenceMessageId"] = reference_message_id
        value = await self._submit_send(payload, key)
        return await self._await_send_receipt(thread, key, value)

    async def send_group_note(
        self, thread: str, key: str, *, title: str, text: str, entry_format: str, extra: str
    ) -> dict:
        payload = {"kind": "group_note", "threadId": thread, "title": title, "text": text}
        if entry_format:
            payload["format"] = entry_format
        if extra:
            payload["extra"] = extra
        value = await self._submit_send(payload, key)
        return await self._await_send_receipt(thread, key, value)

    async def send_intent_receipt(self, thread: str, key: str, send_id: str | None) -> dict:
        value = await self.send_by_key(key)
        return await self._await_send_receipt(thread, key, value, expected_id=send_id)

    async def sticker_send_receipt(
        self, thread, key, *, initial=None, job_id=None, record_job=None
    ):
        """Sticker jobs use available/accepted receipts, unlike image/voice jobs."""
        value = initial
        deadline = asyncio.get_running_loop().time() + self.send_timeout
        try:
            async with asyncio.timeout(self.send_timeout):
                while True:
                    if value is None:
                        value = await self.job(job_id) if job_id else await self.send_by_key(key)
                    if (
                        not isinstance(value.get("id"), str)
                        or not value["id"]
                        or (job_id and value["id"] != job_id)
                        or value.get("kind") != "sticker_send"
                        or value.get("accountId") != self.account_id
                        or value.get("threadId") != thread
                    ):
                        raise SendError("needs_review", key, job_id)
                    job_id = value["id"]
                    if record_job:
                        record_job(job_id)
                    payload = value.get("result")
                    payload = payload if isinstance(payload, dict) else {}
                    top_server_id = value.get("serverMessageId")
                    nested_server_id = payload.get("serverMessageId")
                    server_id = top_server_id if top_server_id is not None else nested_server_id
                    if (
                        value.get("state") == "available"
                        and payload.get("serverAcceptance") == "accepted"
                        and isinstance(server_id, str)
                        and server_id.strip()
                        and len(server_id) <= 128
                        and (top_server_id is None or nested_server_id in {None, top_server_id})
                    ):
                        return {**value, "serverMessageId": server_id}
                    raw_state = value.get("state")
                    raw_phase = value.get("phase")
                    raw_acceptance = payload.get("serverAcceptance")
                    raw_reason = value.get("reason")
                    safe_state = (
                        raw_state
                        if raw_state
                        in {
                            "queued",
                            "running",
                            "available",
                            "needs_review",
                            "failed",
                            "cancelled",
                            "expired",
                            "unsupported",
                        }
                        else "unknown"
                    )
                    safe_phase = (
                        raw_phase
                        if raw_phase
                        in {
                            "queued",
                            "preparing",
                            "downloading",
                            "reserving",
                            "uploading",
                            "submitting",
                            "readback",
                            "projecting",
                            "completed",
                        }
                        else "unknown"
                    )
                    safe_acceptance = (
                        raw_acceptance
                        if raw_acceptance
                        in {"pending", "accepted", "uncertain", "not_attempted", "rejected"}
                        else "unknown"
                    )
                    safe_reason = (
                        raw_reason
                        if isinstance(raw_reason, str) and raw_reason in _SAFE_CODES
                        else ("none" if raw_reason is None else "unknown")
                    )
                    if value.get("state") in {"failed", "cancelled"} and payload.get(
                        "serverAcceptance"
                    ) in {"not_attempted", "rejected"}:
                        if raw_acceptance == "rejected":
                            _log_service_code(payload)
                        logger.warning(
                            "WeChat Native 表情发送回执失败：receipt_key=%s job_id=%s state=%s "
                            "phase=%s acceptance=%s reason=%s",
                            key,
                            job_id,
                            safe_state,
                            safe_phase,
                            safe_acceptance,
                            safe_reason,
                        )
                        raise SendError("failed", key, job_id)
                    if value.get("state") not in {"queued", "running"}:
                        logger.warning(
                            "WeChat Native 表情发送回执待核对：receipt_key=%s job_id=%s state=%s "
                            "phase=%s acceptance=%s reason=%s has_server_id=%s",
                            key,
                            job_id,
                            safe_state,
                            safe_phase,
                            safe_acceptance,
                            safe_reason,
                            isinstance(server_id, str) and bool(server_id.strip()),
                        )
                        raise SendError("needs_review", key, job_id)
                    if asyncio.get_running_loop().time() >= deadline:
                        logger.warning(
                            "WeChat Native 表情发送回执轮询超时：receipt_key=%s job_id=%s state=%s "
                            "phase=%s acceptance=%s",
                            key,
                            job_id,
                            safe_state,
                            safe_phase,
                            safe_acceptance,
                        )
                        raise SendError("needs_review", key, job_id)
                    await asyncio.sleep(self.poll_interval)
                    value = None
        except (NativeAPIError, TimeoutError) as error:
            logger.warning(
                "WeChat Native 表情发送回执查询异常：receipt_key=%s job_id=%s error_type=%s "
                "http=%s code=%s",
                key,
                job_id,
                type(error).__name__,
                error.status if isinstance(error, NativeAPIError) else None,
                error.code if isinstance(error, NativeAPIError) else "none",
            )
            raise SendError("needs_review", key, job_id) from None

    async def send_image(
        self,
        thread: str,
        data: bytes,
        content_type: str,
        key: str,
        *,
        record_job: Callable[[str], None],
        before_send: Callable[[], Awaitable[None]],
        image_quality: str | None = None,
        source: dict | None = None,
    ) -> dict:
        """Stage bytes, submit one image job, then read that job without resubmitting."""
        suffix = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}
        if validate_image_bytes(data) != content_type:
            raise ValueError("发送图片 MIME 与内容不匹配")
        return await self._send_media(
            thread,
            data,
            content_type,
            key,
            kind="image",
            filename="image." + suffix[content_type],
            record_job=record_job,
            before_send=before_send,
            image_quality=image_quality,
            source=source,
        )

    async def send_voice(
        self,
        thread: str,
        data: bytes,
        content_type: str,
        key: str,
        *,
        record_job: Callable[[str], None],
        before_send: Callable[[], Awaitable[None]],
        record_chunks: Callable[[list], None],
    ) -> dict:
        if validate_voice_bytes(data) != content_type:
            raise ValueError("发送语音 MIME 与内容不匹配")
        if content_type == "audio/wav":
            data = _normalize_streaming_wav(data)
        suffix = {
            "audio/wav": "wav",
            "audio/mpeg": "mp3",
            "audio/flac": "flac",
            "audio/ogg": "ogg",
            "audio/aac": "aac",
            "audio/mp4": "m4a",
            "audio/webm": "webm",
            "audio/silk": "silk",
        }
        return await self._send_media(
            thread,
            data,
            content_type,
            key,
            kind="voice",
            filename="voice." + suffix[content_type],
            record_job=record_job,
            before_send=before_send,
            record_chunks=record_chunks,
        )

    async def _video_limit(self) -> int:
        try:
            capabilities = await self._request("GET", self.prefix + "/capabilities")
        except NativeAPIError as error:
            if error.status in {404, 405}:
                raise ValueError("当前 Native 未提供视频发送能力") from None
            raise
        kinds = capabilities.get("mediaKinds")
        send_limits = capabilities.get("mediaSendMaxBytes")
        send_limit = send_limits.get("video") if isinstance(send_limits, dict) else None
        upload_limit = capabilities.get("mediaUploadMaxBytes")
        if (
            not isinstance(kinds, list)
            or "video" not in kinds
            or type(send_limit) is not int
            or send_limit <= 0
            or type(upload_limit) is not int
            or upload_limit <= 0
        ):
            raise ValueError("当前 Native 未提供视频发送能力或有效大小上限")
        return min(self.video_max_bytes, send_limit, upload_limit)

    async def load_outgoing_video(self, video) -> tuple[bytes, str]:
        limit = await self._video_limit()
        source = await _outgoing_media_reference(video.file, video.url, video.path)
        return await _load_outgoing_media(source, kind="video", max_bytes=limit)

    async def send_video(
        self,
        thread: str,
        data: bytes,
        content_type: str,
        key: str,
        *,
        record_job: Callable[[str], None],
        before_send: Callable[[], Awaitable[None]],
    ) -> dict:
        if len(data) > self.video_max_bytes or _video_content_type(data) != content_type:
            raise ValueError("发送视频超过大小限制或 MIME 与内容不匹配")
        filename = "video.mov" if content_type == "video/quicktime" else "video.mp4"
        return await self._send_media(
            thread,
            data,
            content_type,
            key,
            kind="video",
            filename=filename,
            record_job=record_job,
            before_send=before_send,
        )

    async def _upload_source(
        self,
        data,
        content_type: str,
        filename: str,
        key: str,
        *,
        upload_seconds: float | None = None,
        expected=None,
    ) -> dict:
        """Upload bytes or a verified attachment stream and check the source identity."""
        # Native needs the original UTF-8 filename, not a percent-encoded display name.
        form = aiohttp.FormData(quote_fields=expected is None)
        form.add_field("file", data, filename=filename, content_type=content_type)
        options = {}
        if upload_seconds is not None:
            options["timeout"] = aiohttp.ClientTimeout(total=upload_seconds)
        source = await self._request("POST", self.prefix + "/uploads", data=form, **options)
        if (
            not isinstance(source.get("id"), str)
            or not source["id"]
            or source.get("byteLength") != (expected["byte_size"] if expected else len(data))
            or source.get("sha256")
            != (expected["sha256"] if expected else hashlib.sha256(data).hexdigest())
        ):
            raise SendError("upload_identity_mismatch", key)
        return source

    async def stage_image(self, data: bytes, content_type: str, key: str) -> dict | None:
        """Upload one image once, so preparation and fallback share the same source."""
        suffix = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}
        if content_type not in suffix or validate_image_bytes(data) != content_type:
            return None
        return await self._upload_source(data, content_type, "image." + suffix[content_type], key)

    async def prepare_sticker(self, source_id: str, key: str) -> dict | None:
        """Prepare one already staged image as a sticker, without uploading again.

        Returns the prepared sticker, or None when this source cannot become one
        so the caller can fall back to an ordinary image send.
        """
        try:
            value = await self._request(
                "POST",
                self.prefix + "/sticker-preparations",
                json={"sourceId": source_id, "maxEdge": STICKER_MAX_EDGE},
                headers={"Idempotency-Key": key},
                expected_status=202,
            )
            deadline = asyncio.get_running_loop().time() + self.send_timeout
            while True:
                if (
                    not isinstance(value.get("id"), str)
                    or not value["id"]
                    or value.get("kind") != "sticker_prepare"
                    or value.get("accountId") != self.account_id
                    or value.get("sourceId") != source_id
                ):
                    raise SendError("receipt_identity_mismatch", key)
                state = value.get("state")
                if state == "available":
                    prepared = value.get("result")
                    if (
                        isinstance(prepared, dict)
                        and isinstance(prepared.get("id"), str)
                        and prepared["id"]
                        and isinstance(prepared.get("original"), dict)
                        and prepared["original"].get("contentType") == "image/gif"
                    ):
                        return prepared
                    return None
                if state in {"failed", "cancelled", "expired", "unsupported"}:
                    logger.warning(
                        "WeChat Native 表情制备不可用，改用图片发送：state=%s reason=%s",
                        state,
                        value.get("reason") if isinstance(value.get("reason"), str) else "none",
                    )
                    return None
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0 or state not in {"queued", "running"}:
                    return None
                try:
                    async with asyncio.timeout(remaining):
                        await asyncio.sleep(min(self.poll_interval, remaining))
                        value = await self._request(
                            "GET",
                            self.prefix + "/sticker-preparations/" + quote(value["id"], safe=""),
                        )
                except NativeAPIError as error:
                    if error.status in {0, 408, 429} or 500 <= error.status < 600:
                        continue  # Retry this read; the preparation is already submitted.
                    raise
                except TimeoutError:
                    return None
        except (NativeAPIError, TimeoutError):
            logger.warning("WeChat Native 表情制备失败，改用图片发送")
            return None

    async def send_favorite_attachment(
        self, thread, data, content_type, filename, key, *, record_job, before_send
    ):
        return await self._send_media(
            thread,
            data,
            content_type,
            key,
            kind="file",
            filename=filename,
            record_job=record_job,
            before_send=before_send,
        )

    async def stage_batch_item(self, data, content_type, key, *, original):
        if content_type.startswith("image/"):
            source = await self.stage_image(data, content_type, key)
            if not source:
                raise ValueError("invalid_batch_image")
            item = {"kind": "image", "sourceId": source["id"]}
            if original:
                item["imageQuality"] = "original"
            return item
        if len(data) > self.video_max_bytes or _video_content_type(data) != content_type:
            raise ValueError("invalid_batch_video")
        filename = "video.mov" if content_type == "video/quicktime" else "video.mp4"
        source = await self._upload_source(
            data, content_type, filename, key, upload_seconds=VIDEO_TRANSFER_TIMEOUT
        )
        return {"kind": "video", "sourceId": source["id"]}

    async def send_media_batch(self, thread, items, key, *, record_job, before_send):
        if not 2 <= len(items) <= 99:
            raise ValueError("invalid_batch_length")
        payload = {
            "kind": "media_batch",
            "threadId": thread,
            "items": items,
            "asSet": len(items) >= 3,
        }
        await before_send()
        job = await self._submit_send(payload, key)
        job_id = None
        deadline = asyncio.get_running_loop().time() + self.video_send_timeout
        while True:
            if (
                not isinstance(job.get("id"), str)
                or not job["id"]
                or (job_id is not None and job["id"] != job_id)
                or job.get("accountId") != self.account_id
                or job.get("threadId") != thread
                or job.get("kind") != "send_batch"
            ):
                raise SendError("receipt_identity_mismatch", key, job_id)
            if job_id is None:
                job_id = job["id"]
                record_job(job_id)
            state = job.get("state")
            if state in ("failed", "cancelled", "partial", "needs_review"):
                if state in ("failed", "partial"):
                    _log_service_code(job.get("result"))
                raise SendError(state, key, job_id)
            if state == "accepted":
                result = job.get("result")
                rows = result.get("items") if isinstance(result, dict) else None
                if not isinstance(rows, list) or len(rows) != len(items):
                    raise SendError("unknown", key, job_id)
                ids = []
                for index, (item, row) in enumerate(zip(items, rows, strict=True)):
                    if (
                        not isinstance(row, dict)
                        or type(row.get("index")) is not int
                        or row["index"] != index
                        or row.get("sourceId") != item["sourceId"]
                        or row.get("kind") != item["kind"]
                        or row.get("state") != "accepted"
                        or not isinstance(row.get("serverMessageId"), str)
                        or not row["serverMessageId"]
                        or not isinstance(row.get("messageId"), str)
                        or not row["messageId"]
                    ):
                        raise SendError("receipt_identity_mismatch", key, job_id)
                    ids.append(row["messageId"])
                if result.get("messageIds") != ids or len(set(ids)) != len(ids):
                    raise SendError("unknown", key, job_id)
                return job
            remaining = deadline - asyncio.get_running_loop().time()
            if state not in ("queued", "running") or remaining <= 0:
                raise SendError("status_unavailable", key, job_id)
            try:
                async with asyncio.timeout(remaining):
                    await asyncio.sleep(self.poll_interval)
                    job = await self.job(job_id)
            except (NativeAPIError, TimeoutError):
                raise SendError("status_unavailable", key, job_id) from None

    async def _send_media(
        self,
        thread: str,
        data: bytes,
        content_type: str,
        key: str,
        *,
        kind: str,
        filename: str,
        record_job: Callable[[str], None],
        before_send: Callable[[], Awaitable[None]],
        record_chunks=None,
        image_quality: str | None = None,
        source: dict | None = None,
    ) -> dict:
        """Share upload, idempotent submission and job polling for outbound media."""
        if source is None:
            source = await self._upload_source(
                data,
                content_type,
                filename,
                key,
                upload_seconds=VIDEO_TRANSFER_TIMEOUT if kind == "video" else None,
            )
        await before_send()
        payload = {"threadId": thread, "kind": kind, "sourceId": source["id"]}
        if image_quality == "original":
            payload["imageQuality"] = "original"
        value = await self._submit_send(payload, key)
        timeout = {"voice": self.voice_send_timeout, "video": self.video_send_timeout}.get(
            kind, self.send_timeout
        )
        deadline = asyncio.get_running_loop().time() + timeout
        job_id = None
        server_id = None
        voice_chunks = []

        def inspection(state):
            return SendError(state, key, job_id, chunks=voice_chunks)

        while True:
            if (
                not isinstance(value.get("id"), str)
                or not value["id"]
                or (job_id is not None and value["id"] != job_id)
                or value.get("accountId") != self.account_id
                or value.get("threadId") != thread
                or value.get("kind") != "send"
                or value.get("sourceId") != source["id"]
                or (
                    kind != "voice"
                    and server_id is not None
                    and value.get("serverMessageId") != server_id
                )
            ):
                raise inspection("receipt_identity_mismatch")
            if job_id is None:
                job_id = value["id"]
                record_job(job_id)
            if value.get("serverMessageId") is not None:
                server_id = value["serverMessageId"]
            result = value.get("result")
            if kind == "voice" and isinstance(result, dict) and "chunks" in result:
                chunks = result["chunks"]
                if not isinstance(chunks, list) or len(chunks) > 256:
                    raise inspection("unknown")
                for index, chunk in enumerate(chunks):
                    if (
                        not isinstance(chunk, dict)
                        or chunk.get("index") != index
                        or chunk.get("state")
                        not in {"prepared", "submitting", "accepted", "rejected", "needs_review"}
                        or type(chunk.get("durationMs")) is not int
                        or not 0 < chunk["durationMs"] <= 60000
                        or (
                            chunk.get("serverMessageId") is not None
                            and (
                                not isinstance(chunk["serverMessageId"], str)
                                or not chunk["serverMessageId"]
                            )
                        )
                        or (chunk["state"] == "accepted" and not chunk.get("serverMessageId"))
                    ):
                        raise inspection("unknown")
                record_chunks(chunks)
                voice_chunks = chunks
            state = value.get("state")
            if state in {"failed", "cancelled", "partial", "needs_review"}:
                if state in {"failed", "partial"}:
                    _log_service_code(value.get("result"))
                if state in {"failed", "cancelled"} and any(
                    c["state"] == "accepted" for c in voice_chunks
                ):
                    state = "partial"
                raise inspection(state)
            if state in {"accepted", "completed", "succeeded"}:
                result = value.get("result")
                if isinstance(result, dict):
                    if result.get("profileProjection") in {"unknown", "not_applicable"}:
                        raise inspection("needs_review")
                    if kind == "voice" and any(
                        c["state"] in {"rejected", "needs_review"} for c in voice_chunks
                    ):
                        raise inspection("needs_review")
                    ids = result.get("messageIds")
                    complete_voice = (
                        kind == "voice"
                        and bool(voice_chunks)
                        and isinstance(ids, list)
                        and len(ids) == len(voice_chunks)
                        and all(isinstance(item, str) and item for item in ids)
                        and len(set(ids)) == len(ids)
                        and all(chunk["state"] == "accepted" for chunk in voice_chunks)
                        and value.get("serverMessageId") == voice_chunks[-1]["serverMessageId"]
                    )
                    if complete_voice:
                        return value
                    accepted_media = (
                        kind in {"file", "video"}
                        and state == "accepted"
                        and result.get("profileProjection") != "pending"
                    )
                    if (
                        (kind == "image" or accepted_media)
                        and isinstance(value.get("serverMessageId"), str)
                        and value["serverMessageId"]
                        and isinstance(ids, list)
                        and len(ids) == 1
                        and isinstance(ids[0], str)
                        and ids[0]
                    ):
                        return value
            elif state not in {"queued", "running", "submitting"}:
                raise inspection("unknown")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise inspection("status_unavailable")
            try:
                async with asyncio.timeout(remaining):
                    await asyncio.sleep(min(self.poll_interval, remaining))
                    value = await self.job(job_id)
            except NativeAPIError as error:
                if error.status in {0, 408, 429} or 500 <= error.status < 600:
                    continue  # Retry reads only; the POST and upload are never repeated.
                raise inspection("status_unavailable") from None
            except TimeoutError:
                raise inspection("status_unavailable") from None

    async def _group_members_present(self, thread: str, user_ids: list[str]) -> bool:
        for username in user_ids:
            try:
                value = await self._request(
                    "GET",
                    self.prefix
                    + "/groups/"
                    + quote(thread, safe="")
                    + "/members/"
                    + quote(username, safe=""),
                )
            except NativeAPIError as error:
                if error.status == 404 and error.code in {"not_found", "media_not_cached"}:
                    return False
                raise
            if value.get("groupId") != thread or value.get("username") != username:
                raise ValueError("Native 群成员资料身份不匹配，未发送")
            if value.get("state") == "unconfirmed":
                return False
            member = value.get("member")
            if (
                value.get("state") != "present"
                or not isinstance(member, dict)
                or member.get("username") != username
            ):
                raise ValueError("Native 群成员资料无效，未发送")
        return True

    async def prepare_group_mentions(self, thread: str, user_ids: list[str]) -> None:
        """Refresh missing mention metadata before creating any send intent."""
        user_ids = list(dict.fromkeys(user_ids))
        operation_id = None
        try:
            async with asyncio.timeout(self.send_timeout):
                if await self._group_members_present(thread, user_ids):
                    return
                operation = await self._request(
                    "POST",
                    self.prefix + "/groups/" + quote(thread, safe="") + "/members/refresh",
                    json={},
                )
                operation_id = operation.get("id")
                while True:
                    if (
                        not isinstance(operation_id, str)
                        or not operation_id
                        or operation.get("id") != operation_id
                        or operation.get("accountId") != self.account_id
                        or operation.get("kind") != "metadata"
                    ):
                        raise ValueError("Native 群成员刷新回执身份不匹配，未发送")
                    state = operation.get("state")
                    if state == "succeeded":
                        break
                    if isinstance(state, str) and state in {"failed", "cancelled", "interrupted"}:
                        result = operation.get("result")
                        code = (
                            result.get("code") if isinstance(result, dict) else "operation_failed"
                        )
                        raise GroupMembersUnavailable(state, code, operation_id)
                    if not isinstance(state, str) or state not in {"queued", "running"}:
                        raise ValueError("Native 群成员刷新状态无效，未发送")
                    await asyncio.sleep(self.poll_interval)
                    operation = await self._request(
                        "GET", self.prefix + "/operations/" + quote(operation_id, safe="")
                    )
                if not await self._group_members_present(thread, user_ids):
                    raise GroupMembersUnavailable("succeeded", "members_unavailable", operation_id)
        except TimeoutError:
            raise GroupMembersUnavailable("timeout", "timeout", operation_id) from None

    async def send_text(
        self,
        thread: str,
        text: str,
        key: str,
        mentions: dict | None = None,
        *,
        quote: dict | None = None,
    ):
        if not text.strip() or len(text.encode("utf-8")) > 65536:
            raise ValueError("文本必须非空且不超过 64 KiB（含 @名称）")
        if quote is not None:
            if len(text.encode("utf-8")) > 16384:
                raise ValueError("Native 引用回复文本不能超过 16 KiB")
            if (
                not isinstance(quote, dict)
                or set(quote) != {"messageId", "serverId"}
                or any(not isinstance(value, str) or not value for value in quote.values())
            ):
                raise ValueError("Native 引用需要字符串 messageId 和 serverId")
        if not key or any(ord(x) < 33 or ord(x) > 126 for x in key):
            raise ValueError("无效 Idempotency-Key")
        if self.closed:
            raise ValueError("Native 客户端未连接，未提交发送")
        payload = {"threadId": thread, "text": text}
        if mentions:
            payload["mentions"] = mentions
        if quote is not None:
            payload["quote"] = quote
        value = await self._submit_send(payload, key)
        return await self._await_send_receipt(thread, key, value)

    async def _await_send_receipt(self, thread, key, value, *, expected_id=None):
        deadline = asyncio.get_running_loop().time() + self.send_timeout
        send_id = expected_id
        poll_failed = False
        while True:
            if (
                not isinstance(value.get("id"), str)
                or not value["id"]
                or value.get("accountId") != self.account_id
                or value.get("destination") != thread
                or (send_id and send_id != value["id"])
            ):
                raise SendError("receipt_identity_mismatch", key, send_id)
            send_id = value["id"]
            state = value.get("state")
            if state == "accepted":
                return value  # Server acceptance, not proof of recipient delivery.
            if state not in {"queued", "submitting"}:
                if state == "failed" and value.get("errorCode") == "service_rejected":
                    _log_service_code(value)
                safe_state = (
                    state if state in {"needs_review", "failed", "cancelled"} else "unknown"
                )
                raise SendError(safe_state, key, send_id)
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise SendError("status_unavailable" if poll_failed else state, key, send_id)
            await asyncio.sleep(min(self.poll_interval, remaining))
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise SendError("status_unavailable" if poll_failed else state, key, send_id)
            try:
                async with asyncio.timeout(remaining):
                    value = await self.send(send_id)
                poll_failed = False
            except NativeAPIError as error:
                if error.status in {0, 408, 429} or 500 <= error.status < 600:
                    poll_failed = True
                    continue  # Retry only the read, with the same send ID and deadline.
                raise SendError("status_unavailable", key, send_id) from None
            except TimeoutError:
                raise SendError(
                    "status_unavailable" if poll_failed else state, key, send_id
                ) from None

    async def latest_event_cursor(self) -> str:
        try:
            page = await self._request(
                "GET", self.prefix + "/events", params={"newest": "true", "limit": "1"}
            )
        except NativeAPIError as error:
            if error.status == 400:
                raise RuntimeError(
                    "最新事件查询被拒绝。首次绑定需要 Native v2.9.0 或更高版本。"
                ) from None
            raise
        cursor, items = page.get("nextCursor"), page.get("items")
        try:
            cursor_number(cursor)
            if (
                not isinstance(items, list)
                or len(items) > 1
                or (items and (not isinstance(items[0], dict) or items[0].get("cursor") != cursor))
                or (not items and cursor != "0")
            ):
                raise ValueError
        except ValueError:
            raise NativeAPIError(502) from None
        return cursor

    async def events(self, after: str) -> AsyncIterator[dict]:
        cursor_number(after)
        if self.closed:
            raise NativeAPIError(0)
        timeout = aiohttp.ClientTimeout(
            total=None, sock_connect=self.request_timeout, sock_read=self.idle_timeout
        )
        try:
            async with self._session.get(
                self.api_url + self.prefix + "/events/stream",
                params={"after": after},
                headers={"Accept": "text/event-stream", "Last-Event-ID": after},
                allow_redirects=False,
                timeout=timeout,
                read_bufsize=512 * 1024,  # StreamReader's line high-water limit is twice this.
            ) as response:
                if response.status != 200:
                    raise NativeAPIError(
                        response.status, "event_cursor_expired" if response.status == 410 else ""
                    )
                if response.content_type != "text/event-stream":
                    raise NativeAPIError(502)
                lines, event_type, event_id, size = [], "", "", 0
                async for raw in response.content:
                    try:
                        line = raw.decode("utf-8").rstrip("\r\n")
                    except UnicodeDecodeError:
                        raise NativeAPIError(502) from None
                    if line.startswith(":"):
                        continue  # Comments are not part of the pending event frame.
                    size += len(raw)
                    if size > 1024 * 1024:
                        raise NativeAPIError(502)
                    if not line:
                        if lines:
                            try:
                                value = json.loads("\n".join(lines))
                                if not isinstance(value, dict):
                                    raise ValueError
                                if event_type == "error":
                                    code = value.get("error", {}).get("code")
                                    raise NativeAPIError(
                                        410 if code == "event_cursor_expired" else 502, code
                                    )
                                cursor = value.get("cursor", event_id)
                                cursor_number(cursor)
                                if event_id and cursor != event_id:
                                    raise ValueError
                                if not isinstance(value.get("kind"), str) or not isinstance(
                                    value.get("data"), dict
                                ):
                                    raise ValueError
                                value["cursor"] = cursor
                            except (ValueError, AttributeError, TypeError):
                                raise NativeAPIError(502) from None
                            yield value
                        lines, event_type, event_id, size = [], "", "", 0
                    else:
                        field, _, data = line.partition(":")
                        if data.startswith(" "):
                            data = data[1:]
                        if field == "data":
                            lines.append(data)
                        elif field == "event":
                            event_type = data
                        elif field == "id":
                            event_id = data
                # An incomplete frame must be replayed from the last committed cursor.
        except (ValueError, LineTooLong):
            raise NativeAPIError(502) from None
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise NativeAPIError(0, "timeout") from None
