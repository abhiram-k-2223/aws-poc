"""S3-triggered thumbnail generator for TicketDesk attachments.

Reads only the S3 object key and bucket from the event; there is no database
access. The API derives the same deterministic thumbnail key and checks for its
existence with HeadObject before returning a presigned URL.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

import boto3
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

ATTACHMENTS_PREFIX = "attachments/"
THUMBNAILS_PREFIX = "thumbnails/"
THUMBNAIL_SIZE = (320, 320)
JPEG_QUALITY = 85
NON_IMAGE_SUFFIXES = frozenset({".pdf"})


def _get_s3_client() -> Any:
    return boto3.client("s3")


def _parse_attachment_key(key: str) -> tuple[str, str, str] | None:
    """Return (ticket_id, attachment_uuid, filename) for a valid key, else None."""
    if not key.startswith(ATTACHMENTS_PREFIX) or key.endswith("/"):
        return None
    parts = key.split("/")
    if len(parts) != 4:
        return None
    _, ticket_id, attachment_uuid, filename = parts
    if not ticket_id or not attachment_uuid or not filename:
        return None
    return ticket_id, attachment_uuid, filename


def _thumbnail_key(ticket_id: str, attachment_uuid: str) -> str:
    return f"{THUMBNAILS_PREFIX}{ticket_id}/{attachment_uuid}.jpg"


def _create_thumbnail(source_path: Path, target_path: Path) -> None:
    """Resize an image to fit 320x320 JPEG on a white background."""
    with Image.open(source_path) as image:
        image = ImageOps.exif_transpose(image)
        has_alpha = image.mode in ("RGBA", "LA", "PA") or (
            image.mode == "P" and "transparency" in image.info
        )
        if has_alpha:
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            rgb = background
        elif image.mode != "RGB":
            rgb = image.convert("RGB")
        else:
            rgb = image.copy()
        rgb.thumbnail(THUMBNAIL_SIZE)
        rgb.save(target_path, format="JPEG", quality=JPEG_QUALITY, optimize=True)


def _process_object(bucket: str, key: str, s3: Any) -> dict[str, Any]:
    if not key.startswith(ATTACHMENTS_PREFIX) or key.endswith("/"):
        logger.info("Skipping object outside attachments prefix or folder marker: %s", key)
        return {"skipped": True, "reason": "not an attachment object"}

    parsed = _parse_attachment_key(key)
    if parsed is None:
        logger.warning("Skipping object with unexpected attachment key layout: %s", key)
        return {"skipped": True, "reason": "unexpected attachment key layout"}

    ticket_id, attachment_uuid, filename = parsed
    if Path(filename).suffix.lower() in NON_IMAGE_SUFFIXES:
        logger.info("Skipping non-image attachment (PDF): %s", key)
        return {"skipped": True, "reason": "not an image"}

    thumbnail_key = _thumbnail_key(ticket_id, attachment_uuid)
    with tempfile.TemporaryDirectory(prefix="ticketdesk-thumb-") as tmp_dir:
        source_path = Path(tmp_dir) / "source"
        target_path = Path(tmp_dir) / "thumbnail.jpg"

        try:
            s3.download_file(bucket, key, str(source_path))
        except Exception as exc:  # noqa: BLE001 - logged, then re-raised for Lambda retry
            logger.error(
                "Failed to download s3://%s/%s (%s)", bucket, key, type(exc).__name__
            )
            raise

        try:
            _create_thumbnail(source_path, target_path)
        except (UnidentifiedImageError, Image.DecompressionBombError) as exc:
            logger.info(
                "Skipping non-image or unsupported object %s (%s)", key, type(exc).__name__
            )
            return {"skipped": True, "reason": "non-image or unsupported object"}
        except OSError as exc:
            # Pillow raises OSError for truncated/corrupt image data.
            logger.info("Skipping unreadable image %s (%s)", key, type(exc).__name__)
            return {"skipped": True, "reason": "unreadable image"}

        try:
            s3.upload_file(
                str(target_path),
                bucket,
                thumbnail_key,
                ExtraArgs={"ContentType": "image/jpeg"},
            )
        except Exception as exc:  # noqa: BLE001 - logged, then re-raised for Lambda retry
            logger.error(
                "Failed to upload thumbnail s3://%s/%s (%s)",
                bucket,
                thumbnail_key,
                type(exc).__name__,
            )
            raise

    logger.info("Generated thumbnail %s for %s", thumbnail_key, key)
    return {"skipped": False, "thumbnail_key": thumbnail_key}


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """Lambda entry point for S3 ObjectCreated notifications."""
    try:
        record = event["Records"][0]
        bucket = record["s3"]["bucket"]["name"]
        raw_key = record["s3"]["object"]["key"]
    except (KeyError, IndexError, TypeError):
        logger.error("Malformed S3 event: missing Records[0].s3 bucket/key")
        return {"skipped": True, "reason": "malformed event"}

    key = unquote_plus(raw_key)
    try:
        return _process_object(bucket, key, _get_s3_client())
    except Exception:
        logger.exception("Thumbnail generation failed for s3://%s/%s", bucket, key)
        raise
