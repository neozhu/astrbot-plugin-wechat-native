"""Select one attachment from Native's structured forwarded chat history."""

import re
from dataclasses import dataclass

from .native_client import FORWARDED_ITEM_ID, MediaError, is_pdf_filename

_NUMBER = r"[0-9０-９]{1,3}|[一二两三四五六七八九十]{1,3}"
_IMAGE_ORDINAL = re.compile(
    rf"第\s*({_NUMBER})\s*张(?:\s*(?:截图|图片|照片|图(?!表))|(?=\s*$|[，。？?、：:]))"
)
_FILE_ORDINAL = re.compile(rf"第\s*({_NUMBER})\s*(?:份|个)\s*(?:PDF|文档|文件)", re.IGNORECASE)
_IMAGE = re.compile(r"图片|截图|照片|原图|这张图|那张图|里面的图|转发里的图")
_PDF = re.compile(r"PDF|文档|文件", re.IGNORECASE)
_READ = re.compile(
    r"^\s*(?:(?:请|麻烦|帮我|能否|能不能|可以|先|我想|你能|给我|帮忙|再)\s*){0,3}"
    r"(?:看|读|识别|分析|解释|总结|概括|提取|检查|对照|描述)"
)
_DIGITS = dict(zip("一二三四五六七八九", range(1, 10), strict=True)) | {"两": 2}


@dataclass(frozen=True)
class ForwardedAttachment:
    item_id: str
    kind: str
    filename: str = ""


class ForwardedSelectionError(MediaError):
    def __init__(self, kind: str, *, ambiguous: bool = False):
        super().__init__("unavailable", media_kind=kind)
        self.user_message = (
            "请指定转发记录里的一个附件，比如「第 2 张截图」或 PDF 文件名。"
            if ambiguous
            else "这条转发记录里找不到指定的图片或 PDF。"
        )


def _requested_kinds(text: str) -> tuple[str, ...]:
    kinds = []
    read_request = _READ.search(text)
    if _IMAGE_ORDINAL.search(text) or (read_request and _IMAGE.search(text)):
        kinds.append("image")
    if _FILE_ORDINAL.search(text) or (read_request and _PDF.search(text)):
        kinds.append("pdf")
    return tuple(kinds)


def requested_media_kind(text: str) -> str | None:
    kinds = _requested_kinds(text)
    return kinds[0] if kinds else None


def _pdf_filename(item: dict) -> str | None:
    title = item.get("title")
    if is_pdf_filename(title):
        return title.strip()
    extension = item.get("fileExtension")
    if isinstance(extension, str) and extension.casefold() == "pdf":
        title = title.strip() if isinstance(title, str) else ""
        filename = f"{title or '未命名'}.pdf"
        if is_pdf_filename(filename):
            return filename
    return None


def _attachments(history) -> list[ForwardedAttachment]:
    result = []
    remaining = 500

    def walk(items, depth):
        nonlocal remaining
        if not isinstance(items, list) or depth > 4:
            return
        for item in items:
            if remaining == 0:
                return
            remaining -= 1
            if not isinstance(item, dict):
                continue
            kind, item_id = item.get("kind"), item.get("id")
            if isinstance(item_id, str) and FORWARDED_ITEM_ID.fullmatch(item_id):
                if kind == "image":
                    result.append(ForwardedAttachment(item_id, "image"))
                elif kind == "file" and (filename := _pdf_filename(item)):
                    result.append(ForwardedAttachment(item_id, "pdf", filename))
                elif kind == "chat_history":
                    walk(item.get("items"), depth + 1)

    if isinstance(history, dict):
        walk(history.get("items"), 0)
    return result


def _ordinal(value: str) -> int:
    if value.isdecimal():
        return int(value)
    tens, separator, ones = value.partition("十")
    if separator and (not tens or tens in _DIGITS) and (not ones or ones in _DIGITS):
        return 10 * _DIGITS.get(tens, 1) + _DIGITS.get(ones, 0)
    return _DIGITS.get(value, 0)


def select_attachment(text: str, history, kind: str) -> ForwardedAttachment:
    if len(_requested_kinds(text)) != 1:
        raise ForwardedSelectionError(kind, ambiguous=True)
    items = [item for item in _attachments(history) if item.kind == kind]
    if len({item.item_id for item in items}) != len(items):
        raise ForwardedSelectionError(kind, ambiguous=True)
    pattern = _IMAGE_ORDINAL if kind == "image" else _FILE_ORDINAL
    ordinals = pattern.findall(text)
    if len(ordinals) > 1:
        raise ForwardedSelectionError(kind, ambiguous=True)
    folded = text.casefold()
    named_pdf = kind == "pdf" and ".pdf" in folded
    named_items = [item for item in items if named_pdf and item.filename.casefold() in folded]
    if ordinals:
        index = _ordinal(ordinals[0])
        if 1 <= index <= len(items):
            item = items[index - 1]
            if not named_pdf or item in named_items:
                return item
            raise ForwardedSelectionError(kind, ambiguous=True)
        raise ForwardedSelectionError(kind)
    if named_pdf:
        items = named_items
    elif items and isinstance(history, dict) and history.get("truncated") is True:
        raise ForwardedSelectionError(kind, ambiguous=True)
    if len(items) != 1:
        raise ForwardedSelectionError(kind, ambiguous=len(items) > 1)
    return items[0]


def contains_attachment(history, attachment: ForwardedAttachment) -> bool:
    items = [item for item in _attachments(history) if item.item_id == attachment.item_id]
    return items == [attachment]
