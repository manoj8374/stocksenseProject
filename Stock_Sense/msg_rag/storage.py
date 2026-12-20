"""Keeps a copy of each useful article image in a private S3 bucket.

Two objects per image:  news/<date>/<sha1>.png  (full, longest side <= 1600 px)
                        news/<date>/<sha1>_thumb.jpg  (longest side <= 480 px)
The bucket stays private; the API hands browsers short-lived signed links (see signed_url).

Settings (.env): AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION, S3_BUCKET
The IAM user needs s3:PutObject and s3:GetObject on arn:aws:s3:::<bucket>/news/*
"""
import io
import logging
import os
import re
import threading
from typing import Optional

from PIL import Image

logger = logging.getLogger(__name__)

FULL_SIDE = 1600
THUMB_SIDE = 480
KEY_PATTERN = re.compile(r"^news/\d{4}-\d{2}-\d{2}/[0-9a-f]{40}(_thumb\.jpg|\.png)$")

_client = None
_lock = threading.Lock()


def _setting(name: str) -> str:
    return (os.getenv(name) or "").strip()


def available() -> bool:
    return all(_setting(n) for n in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "S3_BUCKET"))


def _s3():
    global _client
    with _lock:
        if _client is None:
            import boto3
            from botocore.config import Config

            region = _setting("AWS_REGION") or "ap-south-1"
            _client = boto3.client(
                "s3",
                region_name=region,
                # Sign links for the regional host. Links signed for the global host get
                # redirected to the region and then fail with SignatureDoesNotMatch.
                endpoint_url=f"https://s3.{region}.amazonaws.com",
                config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
            )
    return _client


def _flatten(image: Image.Image) -> Image.Image:
    """RGB copy with any transparency placed on white."""
    if image.mode in ("RGB", "L"):
        return image.convert("RGB")
    rgba = image.convert("RGBA")
    background = Image.new("RGB", rgba.size, "white")
    background.paste(rgba, mask=rgba.split()[-1])
    return background


def save_image(data: bytes, sha1: str, date: str) -> Optional[dict]:
    """Upload the image and its thumbnail. Returns {"key", "thumb_key"} or None on failure."""
    if not available():
        return None
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        image = _flatten(image)

        full = image.copy()
        full.thumbnail((FULL_SIDE, FULL_SIDE))
        full_bytes = io.BytesIO()
        full.save(full_bytes, "PNG", optimize=True)

        thumb = image.copy()
        thumb.thumbnail((THUMB_SIDE, THUMB_SIDE))
        thumb_bytes = io.BytesIO()
        thumb.save(thumb_bytes, "JPEG", quality=82)

        key, thumb_key = f"news/{date}/{sha1}.png", f"news/{date}/{sha1}_thumb.jpg"
        bucket = _setting("S3_BUCKET")
        _s3().put_object(Bucket=bucket, Key=key, Body=full_bytes.getvalue(), ContentType="image/png")
        _s3().put_object(Bucket=bucket, Key=thumb_key, Body=thumb_bytes.getvalue(), ContentType="image/jpeg")
        return {"key": key, "thumb_key": thumb_key}
    except Exception as e:
        logger.error("Could not save image %s to S3: %s", sha1[:10], e)
        return None


def signed_url(key: str, expires: int = 3600) -> Optional[str]:
    """A link to one stored image that works for `expires` seconds. None for anything else."""
    if not available() or not KEY_PATTERN.match(key or ""):
        return None
    try:
        return _s3().generate_presigned_url(
            "get_object", Params={"Bucket": _setting("S3_BUCKET"), "Key": key}, ExpiresIn=expires
        )
    except Exception as e:
        logger.error("Could not sign S3 link for %s: %s", key, e)
        return None
