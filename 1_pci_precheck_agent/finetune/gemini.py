"""Gemini calls with JSON output, an on-disk cache and retries.

Every response is cached under golden/cache/, so re-running a script costs no API calls.
Only synthetic documents and public PCI DSS concepts are ever sent to Gemini.
"""

import json
import os
import time
from pathlib import Path

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from config import GEMINI_MODEL, GOLDEN_DIR

CACHE_DIR = GOLDEN_DIR / "cache"
# The free tier allows 20 requests per model per day. When a model's daily quota is used up (or the
# model isn't offered), the next one takes over. Each cached response records which model wrote it.
MODELS = list(dict.fromkeys([GEMINI_MODEL, "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.6-flash",
                             "gemini-3.7-flash"]))
ATTEMPTS_PER_MODEL = 4
_unusable: set[str] = set()  # models out of daily quota or not available, for this run
TIMEOUT_MS = 120_000  # a hung request is abandoned and retried
_client = None


def _gemini() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=os.environ["GOOGLE_API_KEY"], http_options=types.HttpOptions(timeout=TIMEOUT_MS))
    return _client


def ask_json(prompt: str, schema: type[BaseModel], cache_key: str, temperature: float = 0.7) -> dict:
    cache = CACHE_DIR / f"{cache_key}.json"
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        data.pop("_model", None)  # which model wrote it; kept in the file for reference
        return data

    config = types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema,
                                         temperature=temperature)
    data, used, last_error = None, None, None
    for model in MODELS:
        if model in _unusable:
            continue
        for attempt in range(ATTEMPTS_PER_MODEL):
            try:
                response = _gemini().models.generate_content(model=model, contents=prompt, config=config)
                data, used = schema.model_validate_json(response.text).model_dump(), model
                break
            except errors.APIError as exc:
                if exc.code == 404 or (exc.code == 429 and "PerDay" in str(exc.details)):
                    _unusable.add(model)  # no point retrying today: move to the next model
                    print(f"    {model}: {'daily quota used up' if exc.code == 429 else 'not available'}, switching model")
                    break
                if exc.code not in (429, 500, 503, 504):
                    raise
                last_error = f"{model}: {exc.code} {exc.message}"
            except (httpx.TransportError, ValidationError) as exc:  # timeout / dropped connection, or bad JSON
                last_error = f"{model}: {type(exc).__name__}"
            print(f"    retrying ({last_error})")
            time.sleep(min(30, 4 * 2 ** attempt))
        if data is not None:
            break
    if data is None:
        raise RuntimeError(f"Gemini failed on all models {MODELS}; last error: {last_error}")

    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({**data, "_model": used}, indent=1, ensure_ascii=False), encoding="utf-8")
    return data


def cached(cache_key: str) -> bool:
    return (CACHE_DIR / f"{cache_key}.json").exists()


def relative(path: Path) -> str:
    return str(path.relative_to(GOLDEN_DIR.parent.parent))
