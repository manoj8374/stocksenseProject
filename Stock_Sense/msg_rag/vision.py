"""Read an article image with a vision model: is it a chart or table, and what does it say?

Uses the OpenAI chat completions API. Any OpenAI-compatible endpoint works too (for example
Groq with VISION_BASE_URL=https://api.groq.com/openai/v1 and a Groq vision model).

Settings (.env):  OPENAI_API_KEY, VISION_MODEL, VISION_BASE_URL, VISION_API_KEY (overrides OPENAI_API_KEY)
"""
import base64
import io
import logging
import os
from typing import Optional

import requests
from PIL import Image

from llm import parse_json_object

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gpt-5.4-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
MAX_SIDE = 1600  # longest side sent to the model, in pixels
USEFUL_KINDS = {"chart", "table", "infographic"}
ALL_KINDS = USEFUL_KINDS | {"photo", "banner", "logo"}

PROMPT = """You are reading an image taken from a financial news article.
Respond with ONLY a JSON object:
{
  "kind": "chart" | "table" | "infographic" | "photo" | "banner" | "logo",
  "title": "the title shown in the image, or \\"\\" if none",
  "description": "2-3 factual sentences on what the image shows, including the main trend or message",
  "data_points": [{"label": "...", "value": "..."}],
  "confidence": "high" | "medium" | "low"
}
Rules:
- "banner" is a decorative headline graphic; "chart", "table" and "infographic" carry real data.
- data_points holds only values you can actually see. Copy printed numbers exactly. Values read off
  an axis are estimates: prefix them with ~.
- Table: one entry per row, label = the row name, value = every other column as "Column: value" pairs.
- Chart: the start, end, high and low of each series with their dates, plus any labelled values.
- Never invent numbers. For photo, banner or logo, data_points is [].
"""


def _api_key() -> Optional[str]:
    return (os.getenv("VISION_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip() or None


def available() -> bool:
    return _api_key() is not None


def to_png_data_uri(data: bytes) -> str:
    """Re-encode as PNG (providers reject AVIF and other newer formats) and cap the size."""
    image = Image.open(io.BytesIO(data))
    image.load()
    if image.mode not in ("RGB", "L"):
        # Flatten transparency onto white so dark text on a transparent table stays readable.
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.split()[-1])
        image = background
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def read_image(data: bytes, hint: str = "", model: Optional[str] = None, timeout: int = 90) -> Optional[dict]:
    """Classify one image and extract what it shows.

    Returns {"kind", "title", "description", "data_points", "confidence", "useful", "model",
    "usage"} or None if the image could not be read. `hint` is the caption or alt text, if any.
    """
    key = _api_key()
    if not key:
        logger.warning("No vision API key set (OPENAI_API_KEY); skipping image")
        return None
    model = model or os.getenv("VISION_MODEL") or DEFAULT_MODEL
    base_url = (os.getenv("VISION_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    try:
        uri = to_png_data_uri(data)
    except Exception as e:
        logger.warning("Image could not be decoded: %s", e)
        return None

    text = PROMPT + (f"\nCaption from the article: {hint.strip()[:300]}" if hint.strip() else "")
    try:
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "response_format": {"type": "json_object"},
                "max_completion_tokens": 4000,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": text},
                    {"type": "image_url", "image_url": {"url": uri}},
                ]}],
            },
            timeout=timeout,
        )
        if response.status_code >= 400:
            logger.error("Vision API error %s: %s", response.status_code, response.text[:300])
            return None
        body = response.json()
        result = parse_json_object(body["choices"][0]["message"]["content"] or "")
    except Exception as e:
        logger.error("Vision request failed: %s", e)
        return None
    if not result:
        logger.warning("Vision model did not return valid JSON")
        return None

    kind = str(result.get("kind") or "").lower()
    if kind not in ALL_KINDS:
        kind = "photo"
    points = []
    for point in result.get("data_points") or []:
        if isinstance(point, dict) and point.get("label") is not None:
            points.append({"label": str(point["label"]), "value": str(point.get("value", ""))})
    # An "infographic" with nothing readable in it is decoration, not data.
    useful = kind in ("chart", "table") or (kind == "infographic" and bool(points))
    usage = body.get("usage") or {}
    return {
        "kind": kind,
        "title": str(result.get("title") or "").strip(),
        "description": str(result.get("description") or "").strip(),
        "data_points": points if useful else [],
        "confidence": str(result.get("confidence") or "medium").lower(),
        "useful": useful,
        "model": model,
        "usage": {"input": usage.get("prompt_tokens"), "output": usage.get("completion_tokens")},
    }
