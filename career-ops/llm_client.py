"""Minimal client for a local OpenAI-compatible chat server (llama.cpp, LM Studio, Ollama).

Uses `requests` when installed and falls back to `urllib.request`, so no pip install
is needed. The one public function, `chat_json`, always returns parsed JSON plus telemetry.
"""

from __future__ import annotations

import json
import os
import re
import time

try:
    import requests  # type: ignore
except ImportError:  # pragma: no cover - exercised only without requests
    requests = None
    import urllib.error
    import urllib.request

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "local-model")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "90"))
# Thinking models (Qwen 3.x, DeepSeek-R1) otherwise spend the whole max_tokens budget
# reasoning and return empty content. Set LLM_REASONING_EFFORT="" to omit the field.
LLM_REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "none")

TEMPERATURE = 0.2
MAX_TOKENS = 600

STRICT_JSON_CORRECTION = (
    "Your previous reply was not valid JSON. Reply again with ONLY one valid JSON "
    "object that follows the requested schema. No markdown fences, no comments, no prose."
)


class LLMError(RuntimeError):
    """Raised when the server cannot be reached or never returns valid JSON."""


def _post(url: str, payload: dict) -> dict:
    if requests is not None:
        try:
            response = requests.post(url, json=payload, timeout=LLM_TIMEOUT)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as error:
            raise LLMError(f"LLM request to {url} failed: {error}") from error

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=LLM_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise LLMError(f"LLM request to {url} failed: {error}") from error


def is_reachable() -> bool:
    """True when the server answers GET /models within a few seconds."""
    url = f"{LLM_BASE_URL}/models"
    try:
        if requests is not None:
            return requests.get(url, timeout=3).ok
        with urllib.request.urlopen(url, timeout=3) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


def extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of text that may include fences or prose."""
    if not text:
        return None
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.DOTALL | re.IGNORECASE)
    candidates = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates.append(text)
    for candidate in candidates:
        candidate = candidate.strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        start = candidate.find("{")
        while start != -1:
            depth, in_string, escaped = 0, False, False
            for index in range(start, len(candidate)):
                char = candidate[index]
                if in_string:
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        in_string = False
                elif char == '"':
                    in_string = True
                elif char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            parsed = json.loads(candidate[start : index + 1])
                            if isinstance(parsed, dict):
                                return parsed
                        except ValueError:
                            pass
                        break
            start = candidate.find("{", start + 1)
    return None


def _complete(messages: list[dict]) -> tuple[str, dict]:
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
    }
    if LLM_REASONING_EFFORT:
        payload["reasoning_effort"] = LLM_REASONING_EFFORT
    started = time.perf_counter()
    body = _post(f"{LLM_BASE_URL}/chat/completions", payload)
    latency_ms = round((time.perf_counter() - started) * 1000)
    try:
        choice = body["choices"][0]
        content = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as error:
        raise LLMError(f"Unexpected response shape: {str(body)[:300]}") from error
    if not content.strip() and choice.get("finish_reason") == "length":
        raise LLMError(
            f"Model hit max_tokens={MAX_TOKENS} with no answer, probably spent on reasoning. "
            "Use a non-thinking model or keep LLM_REASONING_EFFORT=none."
        )
    usage = body.get("usage") or {}
    telemetry = {
        "latency_ms": latency_ms,
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "model": body.get("model") or LLM_MODEL,
    }
    return content, telemetry


def chat_json(system_prompt: str, user_prompt: str) -> tuple[dict, dict]:
    """Call the local model and return (parsed_json, telemetry).

    If the first reply is not parseable JSON, retries once with a strict
    JSON-only correction. Telemetry sums both calls and records `retried`.
    """
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    content, telemetry = _complete(messages)
    parsed = extract_json(content)
    telemetry["retried"] = False
    if parsed is not None:
        return parsed, telemetry

    retry_messages = messages + [
        {"role": "assistant", "content": content[:1500]},
        {"role": "user", "content": STRICT_JSON_CORRECTION},
    ]
    retry_content, retry_telemetry = _complete(retry_messages)
    for key in ("latency_ms", "prompt_tokens", "completion_tokens"):
        telemetry[key] += retry_telemetry[key]
    telemetry["retried"] = True
    parsed = extract_json(retry_content)
    if parsed is None:
        raise LLMError(f"Model did not return valid JSON after retry: {retry_content[:300]!r}")
    return parsed, telemetry
