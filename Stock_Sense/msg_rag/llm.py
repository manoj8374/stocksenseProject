"""Thin wrapper around the Groq chat API.

Groq retires model ids regularly, so the model is configurable (GROQ_MODEL) and
we fall back through a list of alternatives when a model is no longer served.
"""
import json
import logging
import re
from typing import List, Optional

import groq
from groq import Groq

logger = logging.getLogger(__name__)

DEFAULT_MODELS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]


class LLMUnavailable(RuntimeError):
    """Raised when no LLM call can be made (missing key or no usable model)."""


class LLM:
    def __init__(self, api_key: Optional[str], preferred_model: Optional[str] = None):
        self.client = Groq(api_key=api_key) if api_key else None
        models = [preferred_model] if preferred_model else []
        self.models: List[str] = models + [m for m in DEFAULT_MODELS if m not in models]

    @property
    def available(self) -> bool:
        return self.client is not None

    def chat(self, prompt: str, system: Optional[str] = None, temperature: float = 0.3) -> str:
        if not self.client:
            raise LLMUnavailable("GROQ_API_KEY is not set. Add it to Stock_Sense/msg_rag/.env")

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        last_error: Optional[Exception] = None
        for model in list(self.models):
            try:
                response = self.client.chat.completions.create(
                    model=model, messages=messages, temperature=temperature
                )
                if model != self.models[0]:
                    # Remember the model that works so we stop retrying dead ones.
                    self.models.remove(model)
                    self.models.insert(0, model)
                    logger.warning("Switched Groq model to %s", model)
                return (response.choices[0].message.content or "").strip()
            except (groq.NotFoundError, groq.BadRequestError, groq.PermissionDeniedError) as e:
                # Typically "model decommissioned / not found" -> try the next one.
                logger.warning("Groq model %s rejected the request: %s", model, e)
                last_error = e
            except groq.AuthenticationError as e:
                raise LLMUnavailable("GROQ_API_KEY was rejected by Groq. Check the key.") from e
            except groq.RateLimitError as e:
                raise LLMUnavailable("Groq rate limit reached. Please try again in a minute.") from e
        raise LLMUnavailable(f"No usable Groq model. Set GROQ_MODEL in .env. Last error: {last_error}")

    def chat_json(self, prompt: str, system: Optional[str] = None, temperature: float = 0.0) -> Optional[dict]:
        """Ask for a JSON object and parse it leniently. Returns None if unparseable."""
        return parse_json_object(self.chat(prompt, system=system, temperature=temperature))


def parse_json_object(text: str) -> Optional[dict]:
    if not text:
        return None
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
