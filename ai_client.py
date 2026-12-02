"""Google AI Studio (Gemini API) key handling: clean what the user typed, test the key live, and list the models
the key can use. No third-party library (plain HTTPS via urllib). The key is sent only in a request header,
never in a URL, and is never logged or echoed back to the browser.

This module only READS from Google (a model list). It has no connection to LocoNet, the layout or the rails.
"""
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

log = logging.getLogger("totaltraintool")
API_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_PAGES = 5
CHAT_METHOD = "generateContent"
# Models that take a normal text prompt: leave out speech, image, audio, embedding and live-stream variants.
NOT_CHAT_WORDS = ("embedding", "aqa", "imagen", "veo", "tts", "image", "audio", "live", "robotics", "computer-use")

_QUOTES = "\"'`“”‘’"
_ZERO_WIDTH = "​‌‍⁠﻿"


# ----------------------------------------------------------------------------- local key checks
@dataclass
class KeyCheck:
    key: str = ""
    fixes: List[str] = field(default_factory=list)       # things we corrected automatically
    warnings: List[str] = field(default_factory=list)    # suspicious but not blocking
    errors: List[str] = field(default_factory=list)      # the key cannot be used as typed

    @property
    def ok(self) -> bool:
        return bool(self.key) and not self.errors

    def feedback(self) -> str:
        parts = []
        if self.fixes:
            parts.append("Fixed: " + " ".join(self.fixes))
        parts += self.errors + self.warnings
        if self.ok and not self.errors and not self.warnings:
            parts.append("Press Test key to confirm it works.")
        return " ".join(parts)


def clean_key(raw: Optional[str]) -> KeyCheck:
    """Tidy a pasted key and report what was wrong. Never raises."""
    r = KeyCheck()
    s = raw or ""
    if not s.strip(_ZERO_WIDTH + " \t\r\n "):
        return r
    t = s.translate({ord(c): None for c in _ZERO_WIDTH})
    if t != s:
        r.fixes.append("Removed hidden characters.")
    u = t.strip(" \t\r\n ")
    if u != t:
        r.fixes.append("Removed spaces or line breaks before or after the key.")
    v = u
    while len(v) >= 2 and v[0] in _QUOTES and v[-1] in _QUOTES:
        v = v[1:-1].strip()
        r.fixes.append("Removed quotation marks.")
    # Only strip an obvious label such as "GEMINI_API_KEY=" or "Bearer ", never part of the key itself.
    m = re.match(r"^(?:bearer\s+|[A-Za-z0-9_\-]*(?:key|token)[A-Za-z0-9_\-]*\s*[=:]\s*)(\S.*)$", v, re.I)
    if m:
        v = m.group(1).strip(_QUOTES + " ")
        r.fixes.append("Removed the text in front of the key (such as NAME= or Bearer).")
    r.key = v
    if re.search(r"\s", v):
        r.errors.append("The key has a space or line break inside it. Copy it again as one piece.")
    elif not v.isascii():
        r.errors.append("The key has characters that cannot be part of a key. Copy it again from AI Studio.")
    elif len(v) % 2 == 0 and len(v) >= 20 and v[:len(v) // 2] == v[len(v) // 2:]:
        r.errors.append("The key looks like it was pasted twice. Paste it once.")
    # The key's format is deliberately NOT checked: Google has changed it before and valid keys come in different
    # lengths. Only "Test key" (a live check with Google) can say whether a key works.
    return r


def mask_key(key: str) -> str:
    """Safe display form, for example AIza...x9Q2. Never reveals the middle of the key."""
    k = (key or "").strip()
    if len(k) <= 8:
        return "set" if k else ""
    return f"{k[:4]}...{k[-4:]}"


# ----------------------------------------------------------------------------- live test + model list
@dataclass
class KeyTestResult:
    status: str                       # valid | invalid | forbidden | rate_limited | offline | error | empty
    message: str
    models: List[dict] = field(default_factory=list)    # [{"id", "label", "input_tokens"}]
    http_status: int = 0
    detail: str = ""                  # the provider's own error words, trimmed (for the log)

    @property
    def ok(self) -> bool:
        return self.status == "valid"


def _version_of(model_id: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", model_id)
    return float(m.group(1)) if m else 0.0


def _tier_of(model_id: str) -> int:
    if "flash-lite" in model_id:
        return 1
    if "flash" in model_id:
        return 0
    if "pro" in model_id:
        return 2
    return 3


def model_sort_key(model_id: str):
    """Newest version first; within a version Flash, then Flash-Lite, then Pro, then others; stable by name."""
    return (0 if model_id.startswith("gemini") else 1, -_version_of(model_id), _tier_of(model_id), model_id)


def parse_models(pages: List[dict]) -> List[dict]:
    """Keep models that can answer a text prompt (generateContent), newest Flash-class first."""
    seen: Dict[str, dict] = {}
    for page in pages:
        for m in page.get("models", []) or []:
            name = str(m.get("name", ""))
            mid = name[7:] if name.startswith("models/") else name
            if not mid or CHAT_METHOD not in (m.get("supportedGenerationMethods") or []):
                continue
            if any(w in mid.lower() for w in NOT_CHAT_WORDS):
                continue
            disp = str(m.get("displayName") or "").strip()
            seen[mid] = {"id": mid, "label": f"{mid}  ({disp})" if disp and disp != mid else mid,
                         "input_tokens": int(m.get("inputTokenLimit") or 0)}
    return sorted(seen.values(), key=lambda x: model_sort_key(x["id"]))


def _http_get(url: str, key: str, timeout: float):
    req = urllib.request.Request(url, headers={"x-goog-api-key": key, "Accept": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def _error_text(body: bytes) -> str:
    try:
        return str(json.loads(body.decode("utf-8", "replace")).get("error", {}).get("message", ""))
    except Exception:
        return ""


def test_key(key: str, timeout: float = 12.0, _open: Callable = _http_get) -> KeyTestResult:
    """Ask Google for the model list with this key. Returns a plain-language result; never raises and never
    includes the key in the message. The outcome (status only, never the key) is written to the program log."""
    t0 = time.monotonic()
    sink: dict = {}
    res = _test_key(key, timeout, _open, sink)
    res.detail = sink.get("detail", "")
    if res.status != "empty":
        log.log(logging.INFO if res.ok else logging.WARNING, "AI key test (gemini): %s (http=%s, models=%d, %d ms)%s",
                res.status, res.http_status or "-", len(res.models), int((time.monotonic() - t0) * 1000),
                f' detail="{res.detail}"' if res.detail else "")
    return res


def _test_key(key: str, timeout: float, _open: Callable, sink: Optional[dict] = None) -> KeyTestResult:
    k = (key or "").strip()
    if not k:
        return KeyTestResult("empty", "No key entered.")
    pages: List[dict] = []
    token = ""
    try:
        for _ in range(MAX_PAGES):
            url = f"{API_BASE}/models?pageSize=100" + (f"&pageToken={token}" if token else "")
            with _open(url, k, timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            pages.append(data)
            token = str(data.get("nextPageToken") or "")
            if not token:
                break
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        txt = _error_text(body)
        if sink is not None:
            sink["detail"] = error_detail(body)
        code = exc.code
        invalid = code == 401 or (code == 400 and ("API_KEY_INVALID" in body.decode("utf-8", "replace")
                                                  or "api key not valid" in txt.lower()))
        if invalid:
            return KeyTestResult("invalid", "Google rejected this key. Check it for typos, or create a new key in "
                                            "AI Studio.", http_status=code)
        if code == 403:
            return KeyTestResult("forbidden", "Google refused this key. It may be restricted to other apps, the "
                                              "Gemini API may be turned off for this account or region, or a work "
                                              "or school administrator may have blocked it.", http_status=code)
        if code == 429:
            return KeyTestResult("rate_limited", "Google says there are too many requests or the free quota is used "
                                                 "up. Wait a while and try again.", http_status=code)
        return KeyTestResult("error", f"Google returned an unexpected error (HTTP {code}). {txt}".strip(),
                             http_status=code)
    except (urllib.error.URLError, TimeoutError, OSError):
        return KeyTestResult("offline", "Could not reach Google. Check this PC's internet connection (a PC joined "
                                        "only to the LNWI Wi-Fi has none).")
    except (ValueError, json.JSONDecodeError):
        return KeyTestResult("error", "Google sent a reply this program could not read.")
    models = parse_models(pages)
    if not models:
        return KeyTestResult("valid", "The key was accepted, but it lists no models that can answer text prompts.",
                             models, 200)
    return KeyTestResult("valid", f"The key was accepted. {len(models)} models are available to it.", models, 200)


def check_saved_model(saved: str, models: List[dict]) -> str:
    """'' if fine or nothing to check; otherwise a warning that the saved model is no longer offered."""
    if not saved or not models:
        return ""
    if any(m["id"] == saved for m in models):
        return ""
    return (f"The saved Gemini model '{saved}' is no longer offered to your key. Choose another model in "
            "Setup > AI Assistant.")


# ----------------------------------------------------------------------------- chat (generateContent)
USAGE_URL = "https://ai.dev/usage?tab=rate-limit"      # Google's own page showing usage against the limits
CHAT_TIMEOUT_S = 120.0                                  # thinking models can take a while to answer
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
_BLOCK_FINISH = ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION", "IMAGE_SAFETY")


@dataclass
class AIResponse:
    reply_text: str = ""
    success: bool = False
    error_message: str = ""              # plain words for the user; never contains the key
    fallback_recommended: bool = False   # True: another model, or waiting, may help
    status: str = ""                     # ok | rate_limited | invalid_key | forbidden | model_not_found | too_long |
                                         # blocked | server_busy | offline | timeout | empty | error
    http_status: int = 0
    retry_after_s: Optional[float] = None
    truncated: bool = False              # the reply stopped at the model's output limit
    prompt_tokens: int = 0               # as counted by Google, when it says
    reply_tokens: int = 0
    elapsed_ms: int = 0
    # --- troubleshooting detail (never contains the key or the user's text) ---
    provider: str = ""                   # gemini | groq
    model_used: str = ""                 # the model that produced this result (the backup, after a fall back)
    detail: str = ""                     # the provider's own error status and message, trimmed
    request_id: str = ""                 # the provider's request id, when it sends one
    rate_info: str = ""                  # remaining-quota headers when the provider sends them (Groq)
    via_backup: bool = False             # True when the primary failed and the backup answered or also failed
    attempts: str = ""                   # for example "gemini/a: server_busy -> groq/b: ok"


_SECRET_LIKE = re.compile(r"(AIza[\w\-]{20,}|gsk_[\w]{20,}|sk-[\w\-]{20,}|Bearer\s+\S+)")


def safe_detail(text: str, limit: int = 220) -> str:
    """A provider's error text made safe for the log and the screen: secrets masked, one line, trimmed."""
    t = _SECRET_LIKE.sub("***", " ".join(str(text or "").split()))
    return t if len(t) <= limit else t[: limit - 3] + "..."


def error_detail(body: bytes) -> str:
    """The error status word and message from a Google or OpenAI-style error body, for example
    'UNAVAILABLE: The model is overloaded.'. Empty when the body has none."""
    try:
        err = json.loads(body.decode("utf-8", "replace")).get("error", {})
        if isinstance(err, str):
            return safe_detail(err)
        word = str(err.get("status") or err.get("type") or err.get("code") or "")
        msg = str(err.get("message") or "")
        return safe_detail(f"{word}: {msg}" if word and msg else (word or msg))
    except Exception:
        return safe_detail(body.decode("utf-8", "replace")[:300]) if body else ""


def estimate_tokens(text: str) -> int:
    """Rough size in tokens (about 4 characters each). Only a guide for the size meter."""
    return (len(text or "") + 3) // 4


def build_chat_body(system_text: str, turns: List[tuple], max_output_tokens: Optional[int] = None) -> dict:
    """The request Google expects. turns = [("user" | "model", text), ...], oldest first, ending with a user turn."""
    body: dict = {"contents": [{"role": r, "parts": [{"text": t}]} for r, t in turns]}
    if system_text:
        body["systemInstruction"] = {"parts": [{"text": system_text}]}
    if max_output_tokens:
        body["generationConfig"] = {"maxOutputTokens": int(max_output_tokens)}
    return body


def _http_post(url: str, key: str, body: bytes, timeout: float):
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "x-goog-api-key": key, "Content-Type": "application/json", "Accept": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def _retry_seconds(body: bytes, headers) -> Optional[float]:
    """How long Google says to wait: the RetryInfo detail, the message text ('retry in 27.9s') or Retry-After."""
    try:
        err = json.loads(body.decode("utf-8", "replace")).get("error", {})
    except Exception:
        err = {}
    for d in err.get("details") or []:
        if str(d.get("@type", "")).endswith("RetryInfo"):
            m = re.match(r"^\s*([\d.]+)\s*s", str(d.get("retryDelay", "")))
            if m:
                return float(m.group(1))
    m = re.search(r"retry in ([\d.]+)\s*s", str(err.get("message", "")), re.I)
    if m:
        return float(m.group(1))
    try:
        ra = headers.get("Retry-After") if headers else None
        return float(ra) if ra else None
    except (TypeError, ValueError, AttributeError):
        return None


def _wait_text(seconds: Optional[float]) -> str:
    if not seconds:
        return ""
    s = int(seconds + 0.999)
    return f" Google suggests waiting about {s} second{'s' if s != 1 else ''}."


def _chat_error(code: int, body: bytes, headers, model: str) -> AIResponse:
    txt = _error_text(body)
    low = (txt + " " + body.decode("utf-8", "replace")).lower()
    r = AIResponse(http_status=code, provider="gemini", model_used=model, detail=error_detail(body))
    if code == 429:
        r.status, r.fallback_recommended = "rate_limited", True
        r.retry_after_s = _retry_seconds(body, headers)
        r.error_message = ("Google refused the request (HTTP 429). This is usually the free quota or a short per-minute "
                           "limit." + _wait_text(r.retry_after_s) + " Wait a little, choose another model in Setup > AI "
                           "Assistant, or press Open Google usage page to see your limits. Sometimes Google "
                           "returns this even when the usage page shows room left.")
    elif code == 401 or (code == 400 and ("api_key_invalid" in low or "api key not valid" in low)):
        r.status = "invalid_key"
        r.error_message = "Google rejected the key. Check it in Setup > AI Assistant and press Test key."
    elif code == 403:
        r.status = "forbidden"
        r.error_message = ("Google refused this key or model (HTTP 403). The key may be restricted, the Gemini API may "
                           "be off for this account or region, or the model may not be allowed for it.")
    elif code == 404:
        r.status, r.fallback_recommended = "model_not_found", True
        r.error_message = (f"Google does not offer the model '{model}' to this key (it may have been retired). Press "
                           "Refresh models in Setup > AI Assistant and choose another.")
    elif code == 400 and any(w in low for w in ("token", "too long", "exceeds the maximum")):
        r.status = "too_long"
        r.error_message = ("This conversation is too long for the model. Press Clear to start a new one, or lower the "
                           "number of event rows on this page.")
    elif code in (500, 502, 503, 504):
        r.status, r.fallback_recommended = "server_busy", True
        r.error_message = (f"Google's service is busy or briefly unavailable (HTTP {code}). Try again in a moment, or "
                           "choose another model." + (f" Google said: {r.detail}" if r.detail else ""))
    else:
        r.status = "error"
        r.error_message = f"Google returned an unexpected error (HTTP {code}). {safe_detail(txt)}".strip()
    return r


def parse_chat_reply(data: dict) -> AIResponse:
    r = AIResponse(http_status=200)
    usage = data.get("usageMetadata") or {}
    r.prompt_tokens = int(usage.get("promptTokenCount") or 0)
    r.reply_tokens = int(usage.get("candidatesTokenCount") or 0)
    block = (data.get("promptFeedback") or {}).get("blockReason")
    cands = data.get("candidates") or []
    if block and not cands:
        r.status = "blocked"
        r.error_message = (f"Google blocked the request ({block}). Rephrase the question or start a new conversation.")
        return r
    if not cands:
        r.status = "empty"
        r.error_message = "Google sent no answer. Try again, or choose another model."
        r.fallback_recommended = True
        return r
    cand = cands[0]
    parts = (cand.get("content") or {}).get("parts") or []
    r.reply_text = "".join(str(p.get("text", "")) for p in parts if not p.get("thought")).strip()
    finish = str(cand.get("finishReason") or "")
    if finish in _BLOCK_FINISH and not r.reply_text:
        r.status = "blocked"
        r.error_message = f"Google stopped the answer for safety reasons ({finish}). Rephrase or start a new conversation."
        return r
    if not r.reply_text:
        r.status = "empty"
        r.error_message = "Google sent an empty answer. Try again, or choose another model."
        r.fallback_recommended = True
        return r
    r.success, r.status = True, "ok"
    r.truncated = finish == "MAX_TOKENS"
    return r


def chat(key: str, model: str, system_text: str, turns: List[tuple], timeout: float = CHAT_TIMEOUT_S,
         max_output_tokens: Optional[int] = None, _open: Callable = _http_post, label: str = "send") -> AIResponse:
    """Send the conversation to Gemini and return the answer or a plain-words error. Never raises. One line goes to
    the program log (model, sizes, status, time); never the key, the text or the answer."""
    t0 = time.monotonic()
    sent_chars = sum(len(t) for _, t in turns) + len(system_text or "")
    res = _chat(key, model, system_text, turns, timeout, max_output_tokens, _open)
    res.elapsed_ms = int((time.monotonic() - t0) * 1000)
    res.provider, res.model_used = res.provider or "gemini", res.model_used or (model or "")
    log_chat_result(label, res, len(turns), sent_chars)
    return res


def log_chat_result(label: str, res: AIResponse, turns: int, sent_chars: int) -> None:
    """One log line per call to any provider: sizes, status, timing and, on a failure, the provider's own words."""
    extra = ""
    if res.retry_after_s:
        extra += f" retry_after={int(res.retry_after_s)}s"
    if res.request_id:
        extra += f" request_id={res.request_id}"
    if res.rate_info:
        extra += f" rate[{res.rate_info}]"
    if res.detail and not res.success:
        extra += f' detail="{res.detail}"'
    log.log(logging.INFO if res.success else logging.WARNING,
            "AI CHAT %s: provider=%s model=%s status=%s http=%s turns=%d sent_chars=%d reply_chars=%d tokens_in=%s "
            "tokens_out=%s%s %d ms", label, res.provider or "-", res.model_used or "-", res.status, res.http_status or "-",
            turns, sent_chars, len(res.reply_text), res.prompt_tokens or "-", res.reply_tokens or "-", extra,
            res.elapsed_ms)


def _chat(key, model, system_text, turns, timeout, max_output_tokens, _open) -> AIResponse:
    k, m = (key or "").strip(), (model or "").strip()
    if not k:
        return AIResponse(status="invalid_key", error_message="No key is saved. Add one in Setup > AI Assistant.")
    if not _MODEL_ID.match(m):
        return AIResponse(status="error", error_message="No model is chosen. Choose one in Setup > AI Assistant.")
    if not turns or turns[-1][0] != "user":
        return AIResponse(status="error", error_message="Nothing to send.")
    body = json.dumps(build_chat_body(system_text, turns, max_output_tokens)).encode("utf-8")
    url = f"{API_BASE}/models/{m}:generateContent"
    try:
        with _open(url, k, body, timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        return _chat_error(exc.code, raw, getattr(exc, "headers", None), m)
    except (TimeoutError, socket.timeout):
        return AIResponse(status="timeout", error_message=(
            f"Google did not answer within {int(timeout)} seconds. Try again, or choose a faster model."))
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
            return AIResponse(status="timeout", error_message=(
                f"Google did not answer within {int(timeout)} seconds. Try again, or choose a faster model."))
        return AIResponse(status="offline", error_message=(
            "Could not reach Google. Check this PC's internet connection (a PC joined only to the LNWI Wi-Fi has none)."))
    except OSError:
        return AIResponse(status="offline", error_message="Could not reach Google. Check this PC's internet connection.")
    except (ValueError, json.JSONDecodeError):
        return AIResponse(status="error", error_message="Google sent a reply this program could not read.")
    return parse_chat_reply(data)


TEST_CHAT_PROMPT = "Reply with the single word OK."


def test_chat(key: str, model: str, timeout: float = 45.0, _open: Callable = _http_post) -> AIResponse:
    """A tiny real request that shows the chosen model answers with this key (the key test only lists models)."""
    return chat(key, model, "", [("user", TEST_CHAT_PROMPT)], timeout, max_output_tokens=None, _open=_open, label="test")


def model_input_limit(key: str, model: str, timeout: float = 12.0, _open: Callable = _http_get) -> int:
    """The model's input size limit in tokens from Google, or 0 when it cannot be found. Never raises."""
    if not (key or "").strip() or not _MODEL_ID.match((model or "").strip()):
        return 0
    try:
        with _open(f"{API_BASE}/models/{model.strip()}", key.strip(), timeout) as resp:
            return int(json.loads(resp.read().decode("utf-8", "replace")).get("inputTokenLimit") or 0)
    except Exception:
        return 0
