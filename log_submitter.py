"""Package recent capture/log files + sanitized config into a <4.5 MB zip and submit via staticforms.dev."""
import io
import json
import logging
import platform
import socket
import urllib.error
import urllib.request
import uuid
import zipfile
from dataclasses import asdict
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from version import __version__

STATICFORMS_URL = "https://api.staticforms.dev/submit"
STATICFORMS_HOST = "api.staticforms.dev"


def _load_secret(env_name: str, attr: str) -> str:
    """Secrets come from an environment variable or a git-ignored _secrets.py (never committed)."""
    import os
    val = os.environ.get(env_name, "").strip()
    if val:
        return val
    try:
        import _secrets  # type: ignore
        return str(getattr(_secrets, attr, "")).strip()
    except Exception:
        return ""


def _load_api_key() -> str:
    return _load_secret("TTT_STATICFORMS_KEY", "STATICFORMS_API_KEY")


STATICFORMS_API_KEY = _load_api_key()

# Forminit (preferred provider). Protected mode: the API key goes in the X-API-KEY header.
FORMINIT_HOST = "forminit.com"
FORMINIT_API_KEY = _load_secret("TTT_FORMINIT_KEY", "FORMINIT_API_KEY")
FORMINIT_FORM_ID = _load_secret("TTT_FORMINIT_FORM", "FORMINIT_FORM_ID")
FORMINIT_MAX_ZIP_BYTES = 20 * 1024 * 1024        # service limit is 25 MB per submission; leave headroom
STATICFORMS_SUBJECT = "mr mass submission"

# Free tier limit is 4.5 MB; keep zip under ~4.3 MB to leave room for multipart framing & text fields.
MAX_ZIP_BYTES = int(4.3 * 1024 * 1024)
CAPTURE_EXTENSIONS = {".csv", ".json", ".log", ".txt"}
SENSITIVE_KEY_TOKENS = ("password", "passwd", "wpa", "secret", "token", "api_key", "apikey")
PROGRAM_LOG_FILENAME = "totaltraintool.log"


def init_program_logger(log_dir: Path) -> logging.Logger:
    """Configure a rotating file logger in log_dir for TotalTrainTool runtime logs."""
    logger = logging.getLogger("totaltraintool")
    logger.setLevel(logging.INFO)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = (log_dir / PROGRAM_LOG_FILENAME).resolve()
        for h in logger.handlers:
            if isinstance(h, RotatingFileHandler) and Path(h.baseFilename).resolve() == log_path:
                return logger
        handler = RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(handler)
    except OSError:
        pass
    return logger


def build_runtime_snapshot(
    cfg: Any,
    l2_status: str,
    l3_metrics: Optional[Dict[str, Any]] = None,
    pkt_count: int = 0,
    err_count: int = 0,
) -> str:
    """Format OS, app version tag, running mode, Layer 3 status, and logging config."""
    l3_m = l3_metrics or {}
    os_str = f"{platform.platform()} (Python {platform.python_version()})"
    lines = [
        f"App Version (GitHub Tag): v{__version__}",
        f"OS / Windows Version: {os_str}",
        f"Layer 2 Mode: {getattr(cfg, 'l2_mode', '?')} | Status: {l2_status}",
        (
            f"Layer 3 Enabled: {getattr(cfg, 'l3_enabled', False)} | "
            f"Status: {l3_m.get('status', 'Unknown')} | "
            f"Endpoint: {getattr(cfg, 'withrottle_host', '')}:{getattr(cfg, 'withrottle_port', '')}"
        ),
        (
            f"Logging Config: level={getattr(cfg, 'log_level', '?')}, "
            f"continuous_csv={getattr(cfg, 'continuous_logging', False)}, "
            f"auto_export_on_reset={getattr(cfg, 'auto_export_on_reset', False)}, "
            f"max_log_file_mb={getattr(cfg, 'max_log_file_mb', 10.0)}, "
            f"max_log_messages={getattr(cfg, 'max_log_messages', 2000)}, "
            f"log_dir={getattr(cfg, 'log_dir', '')}"
        ),
        f"Session Counters: packets={pkt_count}, errors={err_count}",
    ]
    return "\n".join(lines)


def log_program_event(
    event_label: str,
    cfg: Any,
    l2_status: str,
    l3_metrics: Optional[Dict[str, Any]] = None,
    pkt_count: int = 0,
    err_count: int = 0,
    log_dir: Optional[Path] = None,
) -> None:
    """Write a structured runtime snapshot to totaltraintool.log and flush immediately."""
    logger = logging.getLogger("totaltraintool")
    if log_dir is not None and not any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        init_program_logger(log_dir)
    snapshot = build_runtime_snapshot(cfg, l2_status, l3_metrics, pkt_count, err_count)
    logger.info("=== %s ===\n%s", event_label, snapshot)
    for h in logger.handlers:
        try:
            h.flush()
        except Exception:
            pass


def find_recent_capture_and_log_files(log_dir: Path) -> List[Path]:
    """Return files to submit: the program log and its rotated backups first (always the most
    useful for troubleshooting), then capture/log files in log_dir newest-first."""
    if not log_dir.exists() or not log_dir.is_dir():
        return []
    program_names = [PROGRAM_LOG_FILENAME] + [f"{PROGRAM_LOG_FILENAME}.{i}" for i in (1, 2)]
    program = []
    for name in program_names:
        p = log_dir / name
        try:
            if p.is_file() and p.stat().st_size > 0:
                program.append(p)
        except OSError:
            pass
    skip = {p.name for p in program}
    files = [
        p for p in log_dir.iterdir()
        if p.is_file() and p.suffix.lower() in CAPTURE_EXTENSIONS and p.stat().st_size > 0
        and p.name not in skip
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return program + files


def sanitize_config_dict(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of config dict with Wi-Fi passwords and secret-like fields redacted."""
    cleaned: Dict[str, Any] = {}
    for k, v in raw.items():
        kl = k.lower()
        if isinstance(v, dict):
            cleaned[k] = sanitize_config_dict(v)
        elif any(tok in kl for tok in SENSITIVE_KEY_TOKENS):
            cleaned[k] = "***REDACTED***" if v else ""
        else:
            cleaned[k] = v
    return cleaned


def load_sanitized_config_bytes(config_path: Optional[Path], fallback_cfg: Any = None) -> bytes:
    """Load sniffer_config.json (or fallback AppConfig) and redact sensitive values."""
    data: Dict[str, Any] = {}
    if config_path and config_path.exists():
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    if not data and fallback_cfg is not None:
        try:
            data = asdict(fallback_cfg)
        except Exception:
            data = {}
    sanitized = sanitize_config_dict(data)
    return json.dumps(sanitized, indent=2).encode("utf-8")


def _trim_text_tail(raw_bytes: bytes, target_bytes: int, is_csv: bool) -> bytes:
    """Keep the newest lines (preserving CSV header if applicable) within target_bytes."""
    if target_bytes <= 0 or len(raw_bytes) <= target_bytes:
        return raw_bytes[:max(0, target_bytes)]
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines(keepends=True)
    if not lines:
        return b""

    header = lines[0] if (is_csv and len(lines) > 1) else ""
    body_lines = lines[1:] if header else lines
    notice = f"# [TRIMMED TO FIT 4.5MB LIMIT - KEEPING MOST RECENT ENTRIES]\n"
    budget = target_bytes - len(header.encode("utf-8")) - len(notice.encode("utf-8"))
    if budget <= 0:
        return (header + notice).encode("utf-8")[:target_bytes]

    kept: List[str] = []
    used = 0
    for line in reversed(body_lines):
        b_len = len(line.encode("utf-8"))
        if used + b_len > budget:
            break
        kept.append(line)
        used += b_len
    kept.reverse()
    return (header + notice + "".join(kept)).encode("utf-8")


def _zip_with_entries(entries: List[Tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def build_submission_zip(
    log_files: List[Path],
    config_path: Optional[Path] = None,
    fallback_cfg: Any = None,
    max_bytes: int = MAX_ZIP_BYTES,
) -> Tuple[bytes, List[str], List[str]]:
    """Build a zip archive <= max_bytes containing sanitized config and recent logs.

    Returns (zip_bytes, included_filenames, notes).
    """
    entries: List[Tuple[str, bytes]] = []
    included: List[str] = []
    notes: List[str] = []

    cfg_bytes = load_sanitized_config_bytes(config_path, fallback_cfg)
    entries.append(("sniffer_config.json", cfg_bytes))
    included.append("sniffer_config.json (sanitized)")

    current_zip = _zip_with_entries(entries)
    if len(current_zip) > max_bytes:
        return current_zip, included, ["Config alone exceeded size cap"]

    for path in log_files:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            notes.append(f"Skipped {path.name}: {exc}")
            continue

        candidate = entries + [(path.name, raw)]
        candidate_zip = _zip_with_entries(candidate)
        if len(candidate_zip) <= max_bytes:
            entries = candidate
            current_zip = candidate_zip
            included.append(path.name)
            continue

        # File did not fit whole; try trimming from the tail to fit remaining compressed budget.
        remaining_zip_room = max_bytes - len(current_zip)
        if remaining_zip_room < 2048:
            notes.append(f"Omitted older file {path.name} (4.5 MB cap reached)")
            break

        # Binary search an uncompressed byte budget that compresses within max_bytes.
        lo, hi = 0, len(raw)
        best_trimmed: Optional[bytes] = None
        best_zip: Optional[bytes] = None
        is_csv = path.suffix.lower() == ".csv"
        for _ in range(10):
            mid = (lo + hi) // 2
            if mid <= 0:
                break
            trimmed = _trim_text_tail(raw, mid, is_csv=is_csv)
            test_zip = _zip_with_entries(entries + [(path.name, trimmed)])
            if len(test_zip) <= max_bytes:
                best_trimmed = trimmed
                best_zip = test_zip
                lo = mid + 1
            else:
                hi = mid - 1

        if best_trimmed is not None and best_zip is not None and len(best_trimmed) > 0:
            entries = entries + [(path.name, best_trimmed)]
            current_zip = best_zip
            included.append(f"{path.name} (trimmed)")
            notes.append(f"Trimmed {path.name} to fit 4.5 MB limit")
        else:
            notes.append(f"Omitted {path.name} (4.5 MB cap reached)")
        break

    return current_zip, included, notes


def _encode_multipart(fields: Dict[str, str], file_field: str, filename: str, file_bytes: bytes) -> Tuple[bytes, str]:
    boundary = f"----TotalTrainToolBoundary{uuid.uuid4().hex}"
    parts: List[bytes] = []
    for key, val in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: application/zip\r\n\r\n".encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def check_connectivity(
    withrottle_host: str = "192.168.7.1",
    withrottle_port: int = 12090,
    staticforms_host: str = STATICFORMS_HOST,
    timeout: float = 2.0,
) -> Tuple[bool, bool]:
    """Check (internet_reachable, withrottle_lnwi_reachable) via passive TCP connect."""
    internet_ok = False
    for host in (FORMINIT_HOST, staticforms_host):
        try:
            with socket.create_connection((host, 443), timeout=timeout):
                internet_ok = True
                break
        except Exception:
            continue

    lnwi_ok = False
    targets = [(withrottle_host or "192.168.7.1", int(withrottle_port or 12090))]
    if (withrottle_host or "").strip() != "192.168.7.1":
        targets.append(("192.168.7.1", 12090))
    for host, port in targets:
        try:
            with socket.create_connection((host, port), timeout=min(timeout, 1.0)):
                lnwi_ok = True
                break
        except Exception:
            continue

    return internet_ok, lnwi_ok


def submit_logs_to_staticforms(
    name: str,
    email: str,
    note: str,
    zip_bytes: bytes,
    zip_filename: str,
    included_files: Optional[List[str]] = None,
    notes: Optional[List[str]] = None,
    url: str = STATICFORMS_URL,
    api_key: str = STATICFORMS_API_KEY,
    subject: str = STATICFORMS_SUBJECT,
    timeout: float = 30.0,
) -> Tuple[bool, str]:
    """POST the zipped logs and metadata to staticforms.dev."""
    if not api_key:
        return False, "Log submission is not configured in this build (no staticforms key)."
    msg_lines = [
        f"TotalTrainTool v{__version__} Log Submission",
        f"Submitted: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Archive: {zip_filename} ({len(zip_bytes):,} bytes)",
        "",
        "User Note:",
        note.strip() or "(no note provided)",
    ]
    if included_files:
        msg_lines += ["", "Included Files:"] + [f"- {f}" for f in included_files]
    if notes:
        msg_lines += ["", "Packaging Notes:"] + [f"- {n}" for n in notes]

    fields = {
        "apiKey": api_key,
        "subject": subject,
        "name": name.strip() or "TotalTrainTool User",
        "email": email.strip() or "noreply@totaltraintool.local",
        "message": "\n".join(msg_lines),
    }
    body, content_type = _encode_multipart(fields, "attachment", zip_filename, zip_bytes)
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": f"TotalTrainTool/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_resp = resp.read().decode("utf-8", errors="replace")
            if 200 <= resp.status < 300:
                try:
                    parsed = json.loads(raw_resp)
                    if isinstance(parsed, dict) and parsed.get("success") is False:
                        return False, str(parsed.get("message") or "Submission rejected by server.")
                except json.JSONDecodeError:
                    pass
                return True, "Logs submitted to developer successfully."
            return False, f"Server returned HTTP {resp.status}: {raw_resp[:200]}"
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:200]
        return False, f"HTTP {exc.code}: {err_body or exc.reason}"
    except Exception as exc:
        return False, f"Network error: {exc}"


def forminit_configured() -> bool:
    return bool(FORMINIT_API_KEY and FORMINIT_FORM_ID)


def provider_zip_limit() -> int:
    """Largest zip we can send: Forminit's limit if it is configured, otherwise the staticforms limit."""
    return FORMINIT_MAX_ZIP_BYTES if forminit_configured() else MAX_ZIP_BYTES


def _message_text(note: str, zip_filename: str, zip_len: int, included_files, notes) -> str:
    lines = [
        f"TotalTrainTool v{__version__} Log Submission",
        f"Submitted: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Archive: {zip_filename} ({zip_len:,} bytes)",
        "",
        "User Note:",
        note.strip() or "(no note provided)",
    ]
    if included_files:
        lines += ["", "Included Files:"] + [f"- {f}" for f in included_files]
    if notes:
        lines += ["", "Packaging Notes:"] + [f"- {n}" for n in notes]
    return "\n".join(lines)


def submit_logs_to_forminit(
    name: str,
    email: str,
    note: str,
    zip_bytes: bytes,
    zip_filename: str,
    included_files: Optional[List[str]] = None,
    notes: Optional[List[str]] = None,
    form_id: str = "",
    api_key: str = "",
    timeout: float = 60.0,
) -> Tuple[bool, str]:
    """POST the zipped logs to forminit.com (protected mode, API key in the X-API-KEY header)."""
    form_id = form_id or FORMINIT_FORM_ID
    api_key = api_key or FORMINIT_API_KEY
    if not (form_id and api_key):
        return False, "Forminit is not configured in this build."
    if len(zip_bytes) > 25 * 1024 * 1024:
        return False, "Archive is larger than Forminit's 25 MB limit."
    fields = {
        "fi-sender-fullName": name.strip() or "TotalTrainTool User",
        "fi-text-message": _message_text(note, zip_filename, len(zip_bytes), included_files, notes),
    }
    email = email.strip()
    if "@" in email and "." in email.split("@")[-1]:       # an invalid address would fail validation
        fields["fi-sender-email"] = email
    body, content_type = _encode_multipart(fields, "fi-file-logs", zip_filename, zip_bytes)
    req = urllib.request.Request(
        f"https://{FORMINIT_HOST}/f/{form_id}",
        data=body,
        method="POST",
        headers={
            "Content-Type": content_type,
            "Accept": "application/json",
            "X-API-KEY": api_key,
            "User-Agent": f"TotalTrainTool/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if 200 <= resp.status < 300 and isinstance(parsed, dict) and parsed.get("success"):
                ref = (parsed.get("submission") or {}).get("hashId", "")
                return True, "Logs submitted to developer successfully" + (f" (ref {ref})." if ref else ".")
            if 200 <= resp.status < 300 and parsed is None:
                return True, "Logs submitted to developer successfully."
            return False, f"Forminit rejected the submission: {raw[:200]}"
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:200]
        return False, f"Forminit HTTP {exc.code}: {err_body or exc.reason}"
    except Exception as exc:
        return False, f"Network error: {exc}"


def submit_logs(
    name: str,
    email: str,
    note: str,
    zip_bytes: bytes,
    zip_filename: str,
    included_files: Optional[List[str]] = None,
    notes: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """Send logs to the developer: Forminit first, staticforms as the fallback. Every attempt is logged."""
    log = logging.getLogger("totaltraintool")
    errors: List[str] = []
    if forminit_configured():
        ok, msg = submit_logs_to_forminit(name, email, note, zip_bytes, zip_filename, included_files, notes)
        (log.info if ok else log.error)("SUBMIT LOGS via Forminit: %s (%d bytes) -> %s", "OK" if ok else "FAILED",
                                        len(zip_bytes), msg)
        if ok:
            return True, msg
        errors.append(msg)
    if STATICFORMS_API_KEY:
        if len(zip_bytes) > MAX_ZIP_BYTES:
            errors.append(f"Archive ({len(zip_bytes) / 1048576:.1f} MB) is too large for the backup service.")
        else:
            ok, msg = submit_logs_to_staticforms(name, email, note, zip_bytes, zip_filename, included_files, notes)
            (log.info if ok else log.error)("SUBMIT LOGS via staticforms: %s -> %s", "OK" if ok else "FAILED", msg)
            if ok:
                return True, msg + (" (sent via backup service)" if errors else "")
            errors.append(msg)
    if not errors:
        return False, "Log submission is not configured in this build."
    return False, " | ".join(errors)
