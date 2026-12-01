"""Google AI Studio (Gemini API) key handling: clean what the user typed, test the key live, and list the models
the key can use. No third-party library (plain HTTPS via urllib). The key is sent only in a request header,
never in a URL, and is never logged or echoed back to the browser.

This module only READS from Google (a model list). It has no connection to LocoNet, the layout or the rails.
"""
import json
import logging
import re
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
    res = _test_key(key, timeout, _open)
    if res.status != "empty":
        log.info("AI key test: %s (http=%s, models=%d, %d ms)", res.status, res.http_status or "-", len(res.models),
                 int((time.monotonic() - t0) * 1000))
    return res


def _test_key(key: str, timeout: float, _open: Callable) -> KeyTestResult:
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
