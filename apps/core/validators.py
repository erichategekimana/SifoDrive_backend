"""
apps/core/validators.py
=======================
Shared security validators for user-uploaded files and external URLs.
Prevents Stored XSS via .html/.svg uploads, path traversal, extension spoofing,
and oversized file DoS across all Sifo Drive apps.
"""

import os
import uuid
from typing import Iterable, Optional
from urllib.parse import urlparse

from rest_framework import serializers


DANGEROUS_EXTENSIONS = frozenset({
    ".html", ".htm", ".xhtml", ".svg", ".svgz", ".js", ".mjs", ".cjs",
    ".xml", ".xsl", ".xslt", ".php", ".phtml", ".phar", ".asp", ".aspx",
    ".jsp", ".sh", ".bash", ".zsh", ".exe", ".dll", ".bat", ".cmd",
    ".ps1", ".vbs", ".py", ".rb", ".pl", ".cgi", ".jar", ".swf",
})

# Magic-byte header checks keyed by lowercase extension
def _check_magic_bytes(ext: str, head: bytes) -> bool:
    if not head:
        return False
    if ext == ".pdf":
        return head.startswith(b"%PDF-")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == ".gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webm":
        return head.startswith(b"\x1a\x45\xdf\xa3")
    if ext in (".mp4", ".m4a", ".mov"):
        return len(head) >= 12 and head[4:8] == b"ftyp"
    if ext == ".ogg":
        return head.startswith(b"OggS")
    if ext == ".wav":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext == ".mp3":
        return head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    if ext in (".docx", ".pptx", ".xlsx", ".zip"):
        return head.startswith((b"PK\x03\x04", b"PK\x05\x06"))
    if ext in (".doc", ".ppt", ".xls"):
        return head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if ext in (".txt", ".csv"):
        lowered = head.lower()
        if any(marker in lowered for marker in (b"<script", b"<svg", b"<!doctype html", b"<html", b"<iframe", b"javascript:")):
            return False
        return True
    return True


def validate_uploaded_file(
    file_obj,
    *,
    allowed_extensions: Iterable[str],
    max_size_bytes: int,
    rename_uuid: bool = True,
):
    """
    Validate size, extension allowlist, dangerous-type blocklist, and magic bytes.
    Optionally rewrites `file_obj.name` to a safe random UUID filename with the validated extension.
    """
    if not file_obj:
        return file_obj

    allowed = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in allowed_extensions}
    orig_name = os.path.basename(getattr(file_obj, "name", "") or "")
    _, ext = os.path.splitext(orig_name)
    ext = ext.lower()

    if not ext or ext in DANGEROUS_EXTENSIONS or ext not in allowed:
        allowed_list = ", ".join(sorted(allowed))
        raise serializers.ValidationError(
            f"Unsupported file type '{ext or 'unknown'}'. Allowed types: {allowed_list}."
        )

    size = getattr(file_obj, "size", None)
    if size is not None and size > max_size_bytes:
        max_mb = max(1, round(max_size_bytes / (1024 * 1024)))
        raise serializers.ValidationError(f"File exceeds the maximum allowed size of {max_mb} MB.")
    if size == 0:
        raise serializers.ValidationError("Uploaded file is empty.")

    # Read magic bytes safely and rewind stream
    pos = None
    try:
        if hasattr(file_obj, "tell"):
            pos = file_obj.tell()
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        head = file_obj.read(512)
        if isinstance(head, str):
            head = head.encode("utf-8", errors="ignore")
        if not _check_magic_bytes(ext, head):
            raise serializers.ValidationError(
                f"File contents do not match the declared '{ext}' file type."
            )
    finally:
        if hasattr(file_obj, "seek"):
            file_obj.seek(pos if pos is not None else 0)

    if rename_uuid:
        file_obj.name = f"{uuid.uuid4().hex}{ext}"

    return file_obj


def validate_pdf_upload(file_obj, max_size_mb: int = 10):
    return validate_uploaded_file(
        file_obj,
        allowed_extensions={".pdf"},
        max_size_bytes=max_size_mb * 1024 * 1024,
    )


def validate_image_upload(file_obj, max_size_mb: int = 5):
    return validate_uploaded_file(
        file_obj,
        allowed_extensions={".png", ".jpg", ".jpeg", ".webp"},
        max_size_bytes=max_size_mb * 1024 * 1024,
    )


def validate_document_or_image_upload(file_obj, max_size_mb: int = 15):
    return validate_uploaded_file(
        file_obj,
        allowed_extensions={".pdf", ".png", ".jpg", ".jpeg", ".webp", ".doc", ".docx", ".ppt", ".pptx", ".txt"},
        max_size_bytes=max_size_mb * 1024 * 1024,
    )


def validate_proctoring_media_upload(file_obj, max_size_mb: int = 25):
    return validate_uploaded_file(
        file_obj,
        allowed_extensions={".webm", ".mp4", ".ogg", ".wav", ".mp3", ".jpg", ".jpeg", ".png", ".webp"},
        max_size_bytes=max_size_mb * 1024 * 1024,
    )


def validate_lesson_media_upload(file_obj, max_size_mb: int = 50):
    return validate_uploaded_file(
        file_obj,
        allowed_extensions={
            ".pdf", ".png", ".jpg", ".jpeg", ".webp",
            ".mp4", ".webm", ".mp3", ".wav", ".ogg",
            ".doc", ".docx", ".ppt", ".pptx",
        },
        max_size_bytes=max_size_mb * 1024 * 1024,
    )


def validate_safe_http_url(value: Optional[str], *, allow_relative: bool = False) -> str:
    """
    Ensure a user-supplied URL uses only http:// or https:// (or single-slash relative path
    if allow_relative=True). Rejects javascript:, data:, vbscript:, and protocol-relative // URLs.
    """
    url = (value or "").strip()
    if not url:
        return ""
    if allow_relative and url.startswith("/") and not url.startswith("//"):
        return url
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise serializers.ValidationError("URL must start with http:// or https://.")
    return url
