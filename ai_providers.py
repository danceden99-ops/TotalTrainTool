"""Which AI provider and model answers, and what happens when it cannot.

Two providers are supported, both with a free tier and the user's own key: Google Gemini (ai_client.py) and Groq
(groq_client.py). The user picks a primary and a backup model in Setup; each can be on either provider. If a send to the
primary fails with a temporary problem (busy, limit reached, model gone, timeout, empty answer), the same conversation is
sent once to the backup. Everything here is pure Python on top of the two clients, so it is unit tested with fake openers.
"""
import logging
from dataclasses import dataclass
from typing import Callable, List, Optional

import ai_client
import groq_client

log = logging.getLogger("totaltraintool")

GEMINI, GROQ = "gemini", "groq"
PROVIDERS = (GEMINI, GROQ)
NAMES = {GEMINI: "Google Gemini", GROQ: "Groq"}
FALL_BACK_ON = ("server_busy", "rate_limited", "model_not_found", "timeout", "empty")   # temporary or model-specific
KEY_FIELD = {GEMINI: "gemini_api_key", GROQ: "groq_api_key"}


@dataclass(frozen=True)
class Slot:
    provider: str
    model: str

    def label(self) -> str:
        return f"{NAMES.get(self.provider, self.provider)} / {self.model}"

    def short(self) -> str:
        return f"{self.provider}/{self.model}"


def key_for(cfg, provider: str) -> str:
    return (getattr(cfg, KEY_FIELD.get(provider, ""), "") or "").strip()


def _slot(cfg, which: str) -> Optional[Slot]:
    prov = (getattr(cfg, f"ai_{which}_provider", "") or "").strip()
    model = (getattr(cfg, f"ai_{which}_model", "") or "").strip()
    if which == "primary" and not model and (cfg.gemini_model or "").strip():     # settings saved by release 3.0 / early 3.1
        prov, model = GEMINI, cfg.gemini_model.strip()
    if prov in PROVIDERS and model:
        return Slot(prov, model)
    return None


def primary(cfg) -> Optional[Slot]:
    return _slot(cfg, "primary")


def backup(cfg) -> Optional[Slot]:
    b = _slot(cfg, "backup")
    return b if b != primary(cfg) else None


def ready(cfg, slot: Optional[Slot]) -> bool:
    return bool(slot and key_for(cfg, slot.provider))


def providers_with_key(cfg) -> List[str]:
    return [p for p in PROVIDERS if key_for(cfg, p)]


def usage_url(provider: str) -> str:
    return groq_client.USAGE_URL if provider == GROQ else ai_client.USAGE_URL


def usage_label(provider: str) -> str:
    return "Open Groq limits page" if provider == GROQ else "Open Google usage page"


def _client(provider: str):
    return groq_client if provider == GROQ else ai_client


def test_key(provider: str, key: str):
    return _client(provider).test_key(key)


def check_saved_model(provider: str, saved: str, models: list) -> str:
    return _client(provider).check_saved_model(saved, models)


def input_limit(provider: str, key: str, model: str) -> int:
    return _client(provider).model_input_limit(key, model)


def chat_once(slot: Slot, key: str, system_text: str, turns: list, label: str = "send") -> "ai_client.AIResponse":
    res = _client(slot.provider).chat(key, slot.model, system_text, turns, label=label)
    res.provider, res.model_used = slot.provider, res.model_used or slot.model
    return res


def test_chat(slot: Slot, key: str) -> "ai_client.AIResponse":
    res = _client(slot.provider).test_chat(key, slot.model)
    res.provider, res.model_used = slot.provider, res.model_used or slot.model
    return res


def should_fall_back(res: "ai_client.AIResponse") -> bool:
    return (not res.success) and res.status in FALL_BACK_ON


def send(cfg, chosen: Slot, system_text: str, turns: list, label: str = "send",
         _chat: Callable = chat_once, backup_slot: Optional[Slot] = None) -> "ai_client.AIResponse":
    """Send to the chosen model; on a temporary failure send the same conversation once to the backup. The result says
    which model answered (model_used, provider) and whether the backup was involved (via_backup, attempts). One log line
    records a fall back. Never raises."""
    bk = backup_slot if backup_slot is not None else backup(cfg)
    first = _chat(chosen, key_for(cfg, chosen.provider), system_text, turns, label)
    first.attempts = f"{chosen.short()}: {first.status}"
    if first.success or not should_fall_back(first) or bk is None or bk == chosen or not ready(cfg, bk):
        return first
    log.warning("AI CHAT fall back: %s failed (status=%s http=%s) -> trying backup %s", chosen.short(), first.status,
                first.http_status or "-", bk.short())
    second = _chat(bk, key_for(cfg, bk.provider), system_text, turns, label + "-backup")
    second.via_backup = True
    second.attempts = f"{first.attempts} -> {bk.short()}: {second.status}"
    if not second.success:
        second.error_message = (f"{chosen.label()} failed: {first.error_message}  The backup {bk.label()} also failed: "
                                f"{second.error_message}")
    log.info("AI CHAT fall back result: %s", second.attempts)
    return second


def rate_text(info: str) -> str:
    """Groq's remaining-quota line (from groq_client.rate_info) in plain words; '' if there is nothing to say."""
    vals = dict(p.split("=", 1) for p in (info or "").split() if "=" in p)
    parts = []
    if vals.get("req_left"):
        parts.append(f"{vals['req_left']} requests left today" + (f" (resets in {vals['req_reset']})" if vals.get("req_reset") else ""))
    if vals.get("tok_left"):
        parts.append(f"{vals['tok_left']} tokens left this minute" + (f" (resets in {vals['tok_reset']})" if vals.get("tok_reset") else ""))
    return ("Groq says: " + "; ".join(parts) + ".") if parts else ""
