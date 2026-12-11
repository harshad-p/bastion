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
# Send JSON schemas as response_format so the server constrains decoding (Ollama,
# llama.cpp and LM Studio support this). Set LLM_STRUCTURED_OUTPUT=0 to disable.
LLM_STRUCTURED_OUTPUT = os.environ.get("LLM_STRUCTURED_OUTPUT", "1") not in ("0", "false", "no", "")

TEMPERATURE = 0.2
MAX_TOKENS = 700  # default output budget; callers may pass a smaller max_tokens

STRICT_JSON_CORRECTION = (
    "IMPORTANT: a previous attempt was not valid JSON. Reply with ONLY one valid JSON "
    "object that follows the schema. No markdown fences, no comments, no prose."
)
TRUNCATED_CORRECTION = (
    "IMPORTANT: a previous attempt was cut off at the length limit. Reply with ONLY one "
    "valid JSON object and keep every list item much shorter."
)


class LLMError(RuntimeError):
    """Raised when the server cannot be reached or never returns valid JSON."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status  # HTTP status code, when the server answered with an error


def _post(url: str, payload: dict) -> dict:
    if requests is not None:
        try:
            response = requests.post(url, json=payload, timeout=LLM_TIMEOUT)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as error:
            status = error.response.status_code if error.response is not None else None
            raise LLMError(f"LLM request to {url} failed: {error}", status) from error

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
        raise LLMError(f"LLM request to {url} failed: {error}", getattr(error, "code", None)) from error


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


def _balanced_object_end(text: str, start: int) -> int:
    """Index just past the `}` that closes the object opened at `start`, or -1 if never closed."""
    depth, in_string, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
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
                return index + 1
    return -1


def _loads_dict(text: str) -> dict | None:
    """json.loads, then once more after adding commas small models often drop between lines."""
    for attempt in (text, re.sub(r'([\]}"\d]|true|false|null)(\s*\n\s*)(?=["{\[])', r"\1,\2", text)):
        try:
            parsed = json.loads(attempt)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def extract_json(text: str) -> dict | None:
    """Pull the first top-level JSON object out of text that may include fences or prose.

    Never returns an object nested inside a broken or truncated outer object.
    """
    if not text:
        return None
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.DOTALL | re.IGNORECASE)
    candidates = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates.append(text)
    for candidate in candidates:
        candidate = candidate.strip()
        parsed = _loads_dict(candidate)
        if parsed is not None:
            return parsed
        start = candidate.find("{")
        while start != -1:
            end = _balanced_object_end(candidate, start)
            if end == -1:
                break  # truncated: the outer object never closes
            parsed = _loads_dict(candidate[start:end])
            if parsed is not None:
                return parsed
            start = candidate.find("{", end)  # skip past this object, never into it
    return None


_schema_rejected = False  # set once the server refuses response_format, to stop sending it


def _complete(messages: list[dict], schema: dict | None = None, max_tokens: int = MAX_TOKENS) -> tuple[str, dict]:
    global _schema_rejected
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": TEMPERATURE,
        "max_tokens": max_tokens,
    }
    if LLM_REASONING_EFFORT:
        payload["reasoning_effort"] = LLM_REASONING_EFFORT
    structured = bool(schema) and LLM_STRUCTURED_OUTPUT and not _schema_rejected
    if structured:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "response", "strict": True, "schema": schema},
        }
    started = time.perf_counter()
    try:
        body = _post(f"{LLM_BASE_URL}/chat/completions", payload)
    except LLMError as error:
        if not structured or error.status not in (400, 422):
            raise
        _schema_rejected = True  # server does not accept JSON schemas: fall back to prompt-only JSON
        return _complete(messages, max_tokens=max_tokens)
    latency_ms = round((time.perf_counter() - started) * 1000)
    try:
        choice = body["choices"][0]
        content = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as error:
        raise LLMError(f"Unexpected response shape: {str(body)[:300]}") from error
    if not content.strip() and choice.get("finish_reason") == "length":
        raise LLMError(
            f"Model hit max_tokens={max_tokens} with no answer, probably spent on reasoning. "
            "Use a non-thinking model or keep LLM_REASONING_EFFORT=none."
        )
    usage = body.get("usage") or {}
    telemetry = {
        "latency_ms": latency_ms,
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "model": body.get("model") or LLM_MODEL,
        "finish_reason": choice.get("finish_reason"),
        "structured": structured,
    }
    return content, telemetry


def chat_json(
    system_prompt: str, user_prompt: str, schema: dict | None = None, max_tokens: int = MAX_TOKENS
) -> tuple[dict, dict]:
    """Call the local model and return (parsed_json, telemetry).

    If the first reply is not parseable JSON, or was cut off at max_tokens, retries
    once with a correction added to the system prompt. `schema`, a JSON schema, is
    sent as response_format so the server constrains the output to it. The broken reply is not sent
    back, so the retry stays inside the same input-token budget. Telemetry sums
    both calls and records `retried`.
    """
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    content, telemetry = _complete(messages, schema, max_tokens)
    truncated = telemetry["finish_reason"] == "length"
    parsed = None if truncated else extract_json(content)
    telemetry["retried"] = False
    if parsed is not None:
        return parsed, telemetry

    correction = TRUNCATED_CORRECTION if truncated else STRICT_JSON_CORRECTION
    retry_messages = [
        {"role": "system", "content": f"{system_prompt}\n{correction}"},
        {"role": "user", "content": user_prompt},
    ]
    retry_content, retry_telemetry = _complete(retry_messages, schema, max_tokens)
    for key in ("latency_ms", "prompt_tokens", "completion_tokens"):
        telemetry[key] += retry_telemetry[key]
    telemetry["retried"] = True
    telemetry["finish_reason"] = retry_telemetry["finish_reason"]
    parsed = extract_json(retry_content)
    if parsed is None:
        raise LLMError(f"Model did not return valid JSON after retry: {retry_content[:300]!r}")
    return parsed, telemetry
