"""Groq (OpenAI-compatible API) key test, model list and chat. The free Groq tier needs only an API key from
console.groq.com. Plain HTTPS via urllib, no third-party library. The key is sent only in the Authorization header and is
never logged or echoed back.

Like ai_client.py, this module only sends what the in-app chat sends (the conversation) and reads a model list. It has no
connection to LocoNet, the layout or the rails. Results use the same AIResponse and KeyTestResult types as ai_client, so
the rest of the program does not care which provider answered.
"""
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.request
from typing import Callable, List, Optional

from ai_client import AIResponse, KeyTestResult, error_detail, log_chat_result, safe_detail

log = logging.getLogger("totaltraintool")

API_BASE = "https://api.groq.com/openai/v1"
KEYS_URL = "https://console.groq.com/keys"
USAGE_URL = "https://console.groq.com/settings/limits"      # Groq's own page with the limits for the account
USER_AGENT = "TotalTrainTool"          # Groq sits behind a service that rejects the default Python user agent
CHAT_TIMEOUT_S = 120.0
NOT_CHAT_WORDS = ("whisper", "tts", "guard", "embed", "orpheus", "transcri")   # speech, safety and embedding models
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:]*$")
_RATE_HEADERS = (("x-ratelimit-remaining-requests", "req_left"), ("x-ratelimit-remaining-tokens", "tok_left"),
                 ("x-ratelimit-reset-requests", "req_reset"), ("x-ratelimit-reset-tokens", "tok_reset"))


# ----------------------------------------------------------------------------- HTTP
def _headers(key: str, post: bool) -> dict:
    h = {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": USER_AGENT}
    if post:
        h["Content-Type"] = "application/json"
    return h


def _http_get(url: str, key: str, timeout: float):
    return urllib.request.urlopen(urllib.request.Request(url, headers=_headers(key, False)), timeout=timeout)


def _http_post(url: str, key: str, body: bytes, timeout: float):
    return urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST", headers=_headers(key, True)),
                                  timeout=timeout)


def rate_info(headers) -> str:
    """Groq's remaining-quota headers as one short line, for the log and the chat card. Empty if none were sent."""
    parts = []
    for name, label in _RATE_HEADERS:
        try:
            v = headers.get(name) if headers else None
        except Exception:
            v = None
        if v:
            parts.append(f"{label}={safe_detail(v, 30)}")
    return " ".join(parts)


def _request_id(headers, data: Optional[dict] = None) -> str:
    try:
        rid = (headers.get("x-request-id") if headers else "") or ((data or {}).get("x_groq") or {}).get("id") or ""
    except Exception:
        rid = ""
    return safe_detail(str(rid), 60)


def _retry_after(headers) -> Optional[float]:
    try:
        v = headers.get("retry-after") if headers else None
        return float(v) if v else None
    except (TypeError, ValueError, AttributeError):
        return None


# ----------------------------------------------------------------------------- model list and key test
def parse_models(data: dict) -> List[dict]:
    """Chat-capable, active models from GET /models, sorted by name. input_tokens = the context window."""
    seen = {}
    for m in (data or {}).get("data", []) or []:
        mid = str(m.get("id") or "")
        if not mid or m.get("active") is False or any(w in mid.lower() for w in NOT_CHAT_WORDS):
            continue
        ctx = int(m.get("context_window") or 0)
        seen[mid] = {"id": mid, "label": f"{mid}  ({ctx // 1000}K context)" if ctx >= 1000 else mid, "input_tokens": ctx}
    return sorted(seen.values(), key=lambda x: x["id"])


def test_key(key: str, timeout: float = 12.0, _open: Callable = _http_get) -> KeyTestResult:
    """Ask Groq for its model list with this key. Never raises; the message never includes the key."""
    t0 = time.monotonic()
    res = _test_key(key, timeout, _open)
    if res.status != "empty":
        log.log(logging.INFO if res.ok else logging.WARNING, "AI key test (groq): %s (http=%s, models=%d, %d ms)%s",
                res.status, res.http_status or "-", len(res.models), int((time.monotonic() - t0) * 1000),
                f' detail="{res.detail}"' if res.detail else "")
    return res


def _test_key(key: str, timeout: float, _open: Callable) -> KeyTestResult:
    k = (key or "").strip()
    if not k:
        return KeyTestResult("empty", "No key entered.")
    try:
        with _open(f"{API_BASE}/models", k, timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        detail = error_detail(body)
        code = exc.code
        r = KeyTestResult("error", f"Groq returned an unexpected error (HTTP {code}). {detail}".strip(), http_status=code)
        if code == 401:
            r = KeyTestResult("invalid", "Groq rejected this key. Check it for typos, or create a new key at "
                                         "console.groq.com/keys.", http_status=code)
        elif code == 403:
            r = KeyTestResult("forbidden", "Groq refused this key. The account may be restricted or the key may belong "
                                           "to another organization. " + detail, http_status=code)
        elif code == 429:
            r = KeyTestResult("rate_limited", "Groq says there are too many requests. Wait a minute and try again.",
                              http_status=code)
        r.detail = detail
        return r
    except (urllib.error.URLError, TimeoutError, OSError):
        return KeyTestResult("offline", "Could not reach Groq. Check this PC's internet connection (a PC joined only to "
                                        "the LNWI Wi-Fi has none).")
    except (ValueError, json.JSONDecodeError):
        return KeyTestResult("error", "Groq sent a reply this program could not read.")
    models = parse_models(data)
    if not models:
        return KeyTestResult("valid", "The key was accepted, but it lists no models that can answer text prompts.",
                             models, 200)
    return KeyTestResult("valid", f"The key was accepted. {len(models)} models are available to it.", models, 200)


def check_saved_model(saved: str, models: List[dict]) -> str:
    if not saved or not models or any(m["id"] == saved for m in models):
        return ""
    return (f"The saved Groq model '{saved}' is no longer offered to your key. Choose another model in "
            "Setup > AI Assistant.")


def model_input_limit(key: str, model: str, timeout: float = 12.0, _open: Callable = _http_get) -> int:
    """The model's context window from Groq, or 0 when it cannot be found. Never raises."""
    if not (key or "").strip() or not _MODEL_ID.match((model or "").strip()):
        return 0
    try:
        with _open(f"{API_BASE}/models", key.strip(), timeout) as resp:
            for m in json.loads(resp.read().decode("utf-8", "replace")).get("data", []) or []:
                if m.get("id") == model.strip():
                    return int(m.get("context_window") or 0)
    except Exception:
        pass
    return 0


# ----------------------------------------------------------------------------- chat
def build_chat_body(model: str, system_text: str, turns: List[tuple], max_output_tokens: Optional[int] = None) -> dict:
    """The request Groq expects. turns = [("user" | "model", text), ...]; 'model' turns are sent as 'assistant'."""
    msgs = [{"role": "system", "content": system_text}] if system_text else []
    msgs += [{"role": "user" if r == "user" else "assistant", "content": t} for r, t in turns]
    body: dict = {"model": model, "messages": msgs}
    if max_output_tokens:
        body["max_completion_tokens"] = int(max_output_tokens)
    return body


def _chat_error(code: int, body: bytes, headers, model: str) -> AIResponse:
    detail = error_detail(body)
    low = (detail + " " + body.decode("utf-8", "replace")).lower()
    said = f" Groq said: {detail}" if detail else ""
    r = AIResponse(http_status=code, provider="groq", model_used=model, detail=detail,
                   request_id=_request_id(headers), rate_info=rate_info(headers))
    if code == 429:
        r.status, r.fallback_recommended = "rate_limited", True
        r.retry_after_s = _retry_after(headers)
        wait = f" Groq suggests waiting about {int(r.retry_after_s + 0.999)} seconds." if r.retry_after_s else ""
        r.error_message = ("Groq refused the request (HTTP 429): a free-tier limit was reached (requests or tokens per "
                           f"minute or day).{wait} Wait a little or choose another model. Open Groq limits page to see "
                           "your limits." + said)
    elif code == 401:
        r.status = "invalid_key"
        r.error_message = "Groq rejected the key. Check it in Setup > AI Assistant and press Test key."
    elif code == 403:
        r.status = "forbidden"
        r.error_message = "Groq refused this key or model (HTTP 403)." + said
    elif code == 404 or "model_not_found" in low or "does not exist" in low:
        r.status, r.fallback_recommended = "model_not_found", True
        r.error_message = (f"Groq does not offer the model '{model}' to this key (it may have been retired or needs "
                           "terms accepted at console.groq.com). Press Refresh models in Setup and choose another.")
    elif code == 413 or (code == 400 and any(w in low for w in ("too long", "context length", "reduce the length",
                                                                 "request too large", "tokens"))):
        r.status = "too_long"
        r.error_message = ("This conversation is too big for this Groq model or the free per-minute token limit. Press "
                           "Clear to start a new one, lower the number of event rows, or choose a model with a larger "
                           "limit." + said)
    elif code in (500, 502, 503, 504):
        r.status, r.fallback_recommended = "server_busy", True
        r.error_message = (f"Groq's service is busy or briefly unavailable (HTTP {code}). Try again in a moment, or "
                           "choose another model." + said)
    else:
        r.status = "error"
        r.error_message = f"Groq returned an unexpected error (HTTP {code}). {detail}".strip()
    return r


def parse_chat_reply(data: dict, headers=None, model: str = "") -> AIResponse:
    r = AIResponse(http_status=200, provider="groq", model_used=model, request_id=_request_id(headers, data),
                   rate_info=rate_info(headers))
    usage = data.get("usage") or {}
    r.prompt_tokens = int(usage.get("prompt_tokens") or 0)
    r.reply_tokens = int(usage.get("completion_tokens") or 0)
    choices = data.get("choices") or []
    if not choices:
        r.status, r.fallback_recommended = "empty", True
        r.error_message = "Groq sent no answer. Try again, or choose another model."
        return r
    msg = choices[0].get("message") or {}
    text = str(msg.get("content") or "")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()      # some models show their reasoning inline
    if not text:
        r.status, r.fallback_recommended = "empty", True
        r.error_message = "Groq sent an empty answer. Try again, or choose another model."
        return r
    r.reply_text, r.success, r.status = text, True, "ok"
    r.truncated = str(choices[0].get("finish_reason") or "") == "length"
    return r


def chat(key: str, model: str, system_text: str, turns: List[tuple], timeout: float = CHAT_TIMEOUT_S,
         max_output_tokens: Optional[int] = None, _open: Callable = _http_post, label: str = "send") -> AIResponse:
    """Send the conversation to Groq. Never raises. Logs one line (never the key, the text or the answer)."""
    t0 = time.monotonic()
    sent_chars = sum(len(t) for _, t in turns) + len(system_text or "")
    res = _chat(key, model, system_text, turns, timeout, max_output_tokens, _open)
    res.elapsed_ms = int((time.monotonic() - t0) * 1000)
    res.provider, res.model_used = "groq", res.model_used or (model or "")
    log_chat_result(label, res, len(turns), sent_chars)
    return res


def _chat(key, model, system_text, turns, timeout, max_output_tokens, _open) -> AIResponse:
    k, m = (key or "").strip(), (model or "").strip()
    if not k:
        return AIResponse(status="invalid_key", error_message="No Groq key is saved. Add one in Setup > AI Assistant.")
    if not _MODEL_ID.match(m):
        return AIResponse(status="error", error_message="No Groq model is chosen. Choose one in Setup > AI Assistant.")
    if not turns or turns[-1][0] != "user":
        return AIResponse(status="error", error_message="Nothing to send.")
    body = json.dumps(build_chat_body(m, system_text, turns, max_output_tokens)).encode("utf-8")
    try:
        with _open(f"{API_BASE}/chat/completions", k, body, timeout) as resp:
            headers = getattr(resp, "headers", None)
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        return _chat_error(exc.code, raw, getattr(exc, "headers", None), m)
    except (TimeoutError, socket.timeout):
        return AIResponse(status="timeout", fallback_recommended=True, error_message=(
            f"Groq did not answer within {int(timeout)} seconds. Try again, or choose another model."))
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
            return AIResponse(status="timeout", fallback_recommended=True, error_message=(
                f"Groq did not answer within {int(timeout)} seconds. Try again, or choose another model."))
        return AIResponse(status="offline", error_message=(
            "Could not reach Groq. Check this PC's internet connection (a PC joined only to the LNWI Wi-Fi has none)."),
            detail=safe_detail(str(getattr(exc, "reason", "")), 120))
    except OSError:
        return AIResponse(status="offline", error_message="Could not reach Groq. Check this PC's internet connection.")
    except (ValueError, json.JSONDecodeError):
        return AIResponse(status="error", error_message="Groq sent a reply this program could not read.")
    return parse_chat_reply(data, headers, m)


TEST_CHAT_PROMPT = "Reply with the single word OK."


def test_chat(key: str, model: str, timeout: float = 45.0, _open: Callable = _http_post) -> AIResponse:
    return chat(key, model, "", [("user", TEST_CHAT_PROMPT)], timeout, None, _open, "test")
