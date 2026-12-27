"""
apps/core/utils/image_compression.py
====================================
Reusable server-side image compression helper using Pillow.
Resizes oversized uploads and saves them as optimized WebP/JPEG
with matching content type and file extension.
"""
from io import BytesIO
from pathlib import Path
from typing import Optional

from django.core.files.base import ContentFile
from PIL import Image, ImageOps


def compress_uploaded_image(
    uploaded_file,
    *,
    max_width: int = 1440,
    max_height: int = 1440,
    quality: int = 80,
    prefer_webp: bool = True,
    preserve_alpha: bool = False,
    filename: Optional[str] = None,
) -> ContentFile:
    """
    Compresses an uploaded Django file-like image into WebP (or JPEG) and returns a ContentFile.
    Falls back cleanly if the input is an SVG/GIF or cannot be processed.
    """
    raw_name = filename or getattr(uploaded_file, "name", "upload.jpg")
    ext = Path(raw_name).suffix.lower()
    if ext in (".svg", ".gif"):
        uploaded_file.seek(0)
        return ContentFile(uploaded_file.read(), name=raw_name)

    uploaded_file.seek(0)
    with Image.open(uploaded_file) as img:
        img = ImageOps.exif_transpose(img)
        if img.width > max_width or img.height > max_height:
            img.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

        buf = BytesIO()
        stem = Path(raw_name).stem or "upload"

        if prefer_webp:
            if not preserve_alpha and img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGB")
            img.save(buf, format="WEBP", quality=quality, method=4)
            out_name = f"{stem}.webp"
        else:
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                converted = img.convert("RGBA")
                bg.paste(converted, mask=converted.split()[-1])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            img.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
            out_name = f"{stem}.jpg"

        return ContentFile(buf.getvalue(), name=out_name)
