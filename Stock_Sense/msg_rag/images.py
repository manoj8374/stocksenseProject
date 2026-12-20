"""Find the images in a news article that are worth reading (charts, tables, infographics).

Two stages, no AI involved:
1. extract_candidates(): pull image URLs, captions and alt text out of the article HTML and
   drop the obvious junk (logos, icons, ads, trackers, tiny images) from the markup alone.
2. select_images(): download the survivors, check their real size and shape, drop duplicates,
   and rank them by how chart-like they look. The best few are kept.
"""
import hashlib
import io
import logging
import re
from typing import List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import numpy as np
import requests
from bs4 import BeautifulSoup
from PIL import Image

logger = logging.getLogger(__name__)

MAX_IMAGES = 3            # kept per article
MAX_DOWNLOADS = 10        # candidates downloaded per article
MAX_BYTES = 5 * 1024 * 1024
MIN_WIDTH = 400
MIN_HEIGHT = 250
MIN_ASPECT, MAX_ASPECT = 0.4, 3.2   # width / height
MIN_CHART_SCORE = 0.30   # on 76 labelled images: keeps 41/41 charts, lets 9/35 non-charts through to the vision model

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# URL fragments that mark site furniture rather than article content.
JUNK_URL = re.compile(
    r"logo|icon|sprite|avatar|author|profile|gravatar|pixel|tracking|tracker|beacon|"
    r"doubleclick|googlesyndication|adservice|/ads?/|banner|placeholder|spacer|"
    r"share|social|facebook|twitter|whatsapp|telegram|linkedin|instagram|youtube|"
    r"app-?store|google-?play|badge|button|emoji|loader|spinner|1x1",
    re.IGNORECASE,
)
SKIP_EXTENSIONS = (".svg", ".gif", ".ico")
CHART_WORDS = re.compile(
    r"chart|graph|table|plot|infographic|data|source:|trend|index|nifty|sensex|"
    r"price|growth|returns?|performance|%|vs\.?|quarter|q[1-4]|yoy|fii|dii",
    re.IGNORECASE,
)
SRC_ATTRIBUTES = ("data-src", "data-lazy-src", "data-original", "data-lazy", "src")


def _largest_from_srcset(srcset: str) -> Optional[str]:
    """Pick the widest entry from a srcset like 'a.jpg 480w, b.jpg 1200w'."""
    best_url, best_size = None, -1.0
    for part in srcset.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        size = 0.0
        if len(bits) > 1:
            try:
                size = float(bits[1].rstrip("wx"))
            except ValueError:
                size = 0.0
        if size > best_size:
            best_url, best_size = bits[0], size
    return best_url


def _best_src(img) -> Optional[str]:
    for attribute in ("data-srcset", "srcset"):
        if img.get(attribute):
            url = _largest_from_srcset(img[attribute])
            if url and not url.startswith("data:"):
                return url
    picture = img.find_parent("picture")
    if picture:
        for source in picture.find_all("source"):
            srcset = source.get("srcset") or source.get("data-srcset")
            if srcset:
                url = _largest_from_srcset(srcset)
                if url and not url.startswith("data:"):
                    return url
    for attribute in SRC_ATTRIBUTES:
        url = img.get(attribute)
        if url and not url.startswith("data:"):
            return url
    return None


def _declared(img, attribute: str) -> Optional[int]:
    value = str(img.get(attribute) or "").strip().replace("px", "")
    return int(value) if value.isdigit() else None


def _dedupe_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}".lower()


def extract_candidates(soup: BeautifulSoup, base_url: str) -> List[dict]:
    """Stage 1: image candidates from the article markup, with captions and alt text."""
    container = soup.find("article") or soup.find("main") or soup.body or soup
    candidates, seen = [], set()

    def add(url: Optional[str], origin: str, caption: str = "", alt: str = "") -> None:
        if not url:
            return
        url = urljoin(base_url, url.strip())
        if not url.startswith("http"):
            return
        path = urlsplit(url).path.lower()
        if path.endswith(SKIP_EXTENSIONS) or JUNK_URL.search(url):
            return
        key = _dedupe_key(url)
        if key in seen:
            return
        seen.add(key)
        candidates.append({"url": url, "origin": origin, "caption": caption.strip(), "alt": alt.strip()})

    for img in container.find_all("img"):
        width, height = _declared(img, "width"), _declared(img, "height")
        if (width is not None and width < 300) or (height is not None and height < 150):
            continue
        figure = img.find_parent("figure")
        figcaption = figure.find("figcaption") if figure else None
        caption = figcaption.get_text(" ", strip=True) if figcaption else ""
        add(_best_src(img), "body", caption, img.get("alt") or img.get("title") or "")

    # The social-preview image is usually a stock photo, so it goes last.
    for attrs in ({"property": "og:image"}, {"name": "twitter:image"}):
        meta = soup.find("meta", attrs=attrs)
        if meta and meta.get("content"):
            add(meta["content"], "preview")

    return candidates


def chart_score(image: Image.Image) -> Tuple[float, int]:
    """How chart-like an image looks, from pixels alone.

    Charts, tables and screenshots have one flat background colour and few colours overall;
    photographs do not. Returns (share of pixels in the most common colour, number of
    colours needed to cover 90% of the image), measured on a 64x64 copy with 4 bits a channel.
    """
    small = np.asarray(image.convert("RGB").resize((64, 64)), dtype=np.uint16) >> 4
    keys = (small[..., 0] << 8) | (small[..., 1] << 4) | small[..., 2]
    counts = np.sort(np.bincount(keys.ravel(), minlength=4096))[::-1]
    total = counts.sum()
    flat = float(counts[0] / total)
    colours = int(np.searchsorted(np.cumsum(counts), 0.9 * total) + 1)
    return flat, colours


def inspect_image(url: str, referer: str = "") -> Tuple[Optional[dict], str]:
    """Download one image and measure it. Returns (info, '') or (None, reason)."""
    try:
        headers = {"User-Agent": USER_AGENT, "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8"}
        if referer:
            headers["Referer"] = referer
        with requests.get(url, headers=headers, timeout=15, stream=True) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type in ("image/svg+xml", "image/gif") or (content_type and not content_type.startswith("image/")):
                return None, f"not a usable image ({content_type})"
            data = b""
            for block in response.iter_content(64 * 1024):
                data += block
                if len(data) > MAX_BYTES:
                    return None, "larger than 5 MB"
    except Exception as e:
        return None, f"download failed ({type(e).__name__})"

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        return None, "could not be decoded"

    width, height = image.size
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        return None, f"too small ({width}x{height})"
    aspect = width / height
    if not MIN_ASPECT <= aspect <= MAX_ASPECT:
        return None, f"odd shape ({width}x{height})"

    flat, colours = chart_score(image)
    return {
        "width": width,
        "height": height,
        "bytes": len(data),
        "content_type": content_type or f"image/{(image.format or 'jpeg').lower()}",
        "sha1": hashlib.sha1(data).hexdigest(),
        "flat": round(flat, 3),
        "colours": colours,
        "data": data,
    }, ""


def select_images(candidates: List[dict], referer: str = "", max_images: int = MAX_IMAGES) -> Tuple[List[dict], List[dict]]:
    """Stage 2: download candidates and keep the most chart-like few.

    Returns (kept, rejected). Each rejected entry carries a 'reason'.
    """
    passed, rejected, hashes = [], [], set()
    for candidate in candidates[:MAX_DOWNLOADS]:
        info, reason = inspect_image(candidate["url"], referer)
        if info is None:
            rejected.append({**candidate, "reason": reason})
            continue
        if info["sha1"] in hashes:
            rejected.append({**candidate, "reason": "duplicate"})
            continue
        hashes.add(info["sha1"])
        hint = f"{candidate['caption']} {candidate['alt']}"
        score = info["flat"] + (0.15 if CHART_WORDS.search(hint) else 0.0)
        entry = {**candidate, **info, "score": round(score, 3)}
        if score < MIN_CHART_SCORE:
            rejected.append({**entry, "reason": f"looks like a photo (score {score:.2f})"})
        else:
            passed.append(entry)
    for candidate in candidates[MAX_DOWNLOADS:]:
        rejected.append({**candidate, "reason": "over the per-article download limit"})

    passed.sort(key=lambda e: e["score"], reverse=True)
    for entry in passed[max_images:]:
        rejected.append({**entry, "reason": "lower score than the kept images"})
    return passed[:max_images], rejected
