"""In-app Gemini chat: the conversation, its size meter, the transcript and the local copies of what is sent.

Pure Python with no NiceGUI and no network, so it can be unit tested. The network call is in ai_client.chat().

How a conversation works: Google's API remembers nothing between calls, so each send carries the rules (as the system
instruction) and the whole conversation so far. The first message carries the log data (digest, relevant event rows) and
the question; later messages carry only what the user types. History is kept in memory only and is cleared with the Clear
button; a transcript is written to disk only when the user presses Save transcript.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import ai_client
import ai_digest as ad

MAX_SAVED_PROMPTS = 50          # newest copies of sent messages kept in <log folder>/ai_prompts
MAX_SAVED_TRANSCRIPTS = 20      # newest transcripts kept in <log folder>/ai_transcripts
TRANSCRIPT_NAME = re.compile(r"ttt_ai_chat_\d{8}_\d{6}\.md")
WARN_FRACTION = 0.75            # warn when the conversation uses this much of the model's input limit
UNKNOWN_LIMIT_WARN_TOKENS = 100_000


@dataclass
class ChatMessage:
    role: str                   # user | model | error
    text: str                   # what the user typed, Gemini's answer, or the error in plain words
    sent_text: str = ""         # user only: exactly what was sent (the first message also carries the log data)
    data_rows: int = 0          # user only: event rows attached (first message only)
    with_data: bool = False
    note: str = ""              # for example "The answer stopped at the model's output limit."
    source: str = ""            # model messages: "provider/model" that answered
    stamp: str = ""


@dataclass
class SizeStatus:
    level: str                  # ok | warn | over
    tokens: int
    limit: int                  # 0 = unknown
    text: str

    @property
    def can_send(self) -> bool:
        return self.level != "over"


class ChatSession:
    def __init__(self, system_text: str = ad.PREAMBLE) -> None:
        self.system_text = system_text
        self.messages: List[ChatMessage] = []
        self.data_stamp = ""            # when the analysis the first message used was built

    # ------------------------------------------------------------------ state
    @property
    def started(self) -> bool:
        return any(m.role == "user" for m in self.messages)

    @property
    def has_data(self) -> bool:
        return any(m.with_data for m in self.messages)

    def clear(self) -> None:
        self.messages.clear()
        self.data_stamp = ""

    def turns(self) -> List[Tuple[str, str]]:
        """The conversation as the API wants it: user and model turns only (errors are display-only)."""
        return [("user" if m.role == "user" else "model", m.sent_text if m.role == "user" else m.text)
                for m in self.messages if m.role in ("user", "model")]

    # ------------------------------------------------------------------ adding messages
    def add_user(self, question: str, data_text: Optional[str] = None, data_rows: int = 0,
                 data_stamp: str = "") -> ChatMessage:
        """Add the user's message. On the first message data_text (digest, event rows and the question, built by
        ai_digest.build_data_text) is sent instead of the bare question. Later messages carry only the question."""
        q = (question or "").strip()
        first_with_data = bool(data_text) and not self.started
        m = ChatMessage("user", q, sent_text=(data_text if first_with_data else q), data_rows=data_rows if first_with_data else 0,
                        with_data=first_with_data, stamp=datetime.now().strftime("%H:%M:%S"))
        if first_with_data:
            self.data_stamp = data_stamp
        self.messages.append(m)
        return m

    def add_reply(self, resp: "ai_client.AIResponse") -> ChatMessage:
        notes = []
        if resp.via_backup:
            notes.append(f"The primary model could not answer ({resp.attempts}); the backup answered.")
        if resp.truncated:
            notes.append("The answer stopped at the model's output limit; ask it to continue.")
        src = f"{resp.provider}/{resp.model_used}" if resp.provider and resp.model_used else ""
        m = ChatMessage("model", resp.reply_text, note=" ".join(notes), source=src,
                        stamp=datetime.now().strftime("%H:%M:%S"))
        self.messages.append(m)
        return m

    def fail_last(self, error_text: str) -> str:
        """The send failed: take the unanswered user message back out of the conversation (so a retry does not
        send it twice), show the error, and return the user's text so it can be put back in the input box."""
        text = ""
        if self.messages and self.messages[-1].role == "user":
            last = self.messages.pop()
            text = last.text
            if last.with_data:
                self.data_stamp = ""
        self.messages.append(ChatMessage("error", error_text, stamp=datetime.now().strftime("%H:%M:%S")))
        return text

    # ------------------------------------------------------------------ size meter
    def tokens(self, pending: str = "") -> int:
        total = ai_client.estimate_tokens(self.system_text)
        total += sum(ai_client.estimate_tokens(t) for _, t in self.turns())
        return total + ai_client.estimate_tokens(pending)

    def size_status(self, limit: int, pending: str = "") -> SizeStatus:
        n = self.tokens(pending)
        if limit > 0:
            pct = int(100 * n / limit)
            if n >= limit:
                return SizeStatus("over", n, limit, f"About {n:,} tokens: over this model's limit of {limit:,}. "
                                                    "Press Clear to start a new conversation.")
            if n >= WARN_FRACTION * limit:
                return SizeStatus("warn", n, limit, f"About {n:,} tokens ({pct}% of this model's limit of {limit:,}). "
                                                    "The conversation is getting long; consider pressing Clear soon.")
            return SizeStatus("ok", n, limit, f"About {n:,} tokens ({pct}% of this model's limit of {limit:,}).")
        if n >= UNKNOWN_LIMIT_WARN_TOKENS:
            return SizeStatus("warn", n, 0, f"About {n:,} tokens. This is a long conversation, which uses more of your "
                                            "quota on every send; consider pressing Clear.")
        return SizeStatus("ok", n, 0, f"About {n:,} tokens.")

    # ------------------------------------------------------------------ transcript
    def transcript_text(self, model: str, app_version: str = "", when: Optional[datetime] = None) -> str:
        """Markdown of the conversation as the user saw it. The log data is described, not repeated (the exact text
        sent is in the ai_prompts copy). Scrubbed of IP addresses, paths, Wi-Fi names and keys."""
        when = when or datetime.now()
        lines = ["# TotalTrainTool AI chat transcript", "",
                 f"- Saved: {when.strftime('%Y-%m-%d %H:%M:%S')}",
                 f"- Model: {model or '-'}",
                 f"- TotalTrainTool version: {app_version or '-'}", ""]
        for m in self.messages:
            who = {"user": "You", "model": f"AI ({m.source})" if m.source else "AI", "error": "Problem"}[m.role]
            lines.append(f"## {who} ({m.stamp})" if m.stamp else f"## {who}")
            lines.append("")
            lines.append(m.text)
            if m.with_data:
                lines += ["", f"_Log data was attached to this message: session digest and {m.data_rows} event rows "
                              "(the exact text sent is saved in the ai_prompts folder)._"]
            if m.note:
                lines += ["", f"_{m.note}_"]
            lines.append("")
        return ad.scrub("\n".join(lines))


# ----------------------------------------------------------------------------- files (folder given by the caller)
def _prune(folder: Path, pattern: str, keep: int) -> None:
    for old in sorted(folder.glob(pattern))[:-keep]:
        old.unlink()


def save_sent_copy(folder: Path, system_text: str, sent_text: str, number: int, model: str,
                   first: bool, now: Optional[datetime] = None) -> str:
    """Keep a local copy of exactly what one send carried (rules and data only on the first message). Returns the file
    name. Raises OSError if the folder cannot be written."""
    now = now or datetime.now()
    name = f"ttt_ai_prompt_{now.strftime('%Y%m%d_%H%M%S')}_chat{number}.md"
    parts = [f"<!-- TotalTrainTool chat message {number}, model {model or '-'}, sent {now.strftime('%Y-%m-%d %H:%M:%S')} -->"]
    if first:
        parts += ["## System instruction (rules)", system_text, "", "## Message", sent_text]
    else:
        parts += ["## Message (earlier turns of this conversation were sent with it)", sent_text]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("\n".join(parts) + "\n", encoding="utf-8")
    _prune(folder, "ttt_ai_prompt_*.md", MAX_SAVED_PROMPTS)
    return name


def save_transcript(folder: Path, text: str, now: Optional[datetime] = None) -> str:
    """Write the transcript and return its file name. Raises OSError if the folder cannot be written."""
    now = now or datetime.now()
    name = f"ttt_ai_chat_{now.strftime('%Y%m%d_%H%M%S')}.md"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    _prune(folder, "ttt_ai_chat_*.md", MAX_SAVED_TRANSCRIPTS)
    return name
