"""Retry timing for the capture connections (LocoNetOverTcp, USB, WiThrottle).

When a source is not there yet (for example JMRI is still starting after a Windows sign-in) the program tries
again every few seconds, then gives up after a fixed window and tells the user. Pure logic, no network, so it can
be unit tested with a fake clock. Retrying only re-opens a read-only connection; it never sends anything.
"""
import time
from dataclasses import dataclass
from typing import Callable

RETRY_INTERVAL_S = 5.0       # wait between attempts
RETRY_WINDOW_S = 300.0       # stop looking after this long (5 minutes)
LOG_EVERY = 10               # log the first failure, then every 10th attempt


@dataclass
class RetryDecision:
    attempt: int             # failures so far in this window (1 = first)
    elapsed: float           # seconds since the first failure in this window
    give_up: bool            # True when the window is used up
    log_it: bool             # True when this failure should be written to the program log
    wait: float              # seconds to wait before the next attempt


class RetryWindow:
    def __init__(self, interval: float = RETRY_INTERVAL_S, window: float = RETRY_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.interval = float(interval)
        self.window = float(window)
        self._clock = clock
        self._first = None
        self.attempts = 0

    def reset(self) -> None:
        """A connection succeeded: the next failure starts a fresh window."""
        self._first = None
        self.attempts = 0

    def failure(self) -> RetryDecision:
        now = self._clock()
        if self._first is None:
            self._first = now
        self.attempts += 1
        elapsed = now - self._first
        give_up = elapsed >= self.window
        log_it = give_up or self.attempts == 1 or self.attempts % LOG_EVERY == 0
        return RetryDecision(self.attempts, elapsed, give_up, log_it, self.interval)


def window_text(seconds: float = RETRY_WINDOW_S) -> str:
    m = seconds / 60.0
    return f"{int(m)} minute{'s' if int(m) != 1 else ''}" if abs(m - int(m)) < 1e-9 else f"{int(seconds)} seconds"


def waiting_status(what: str, window: float = RETRY_WINDOW_S) -> str:
    """Constant text (no attempt count) so the program log records the change once, not every attempt."""
    return f"Waiting for {what} (retrying for up to {window_text(window)})"


def abandoned_message(what: str, window: float = RETRY_WINDOW_S) -> str:
    return (f"Gave up looking for {what} after {window_text(window)}. When it is available, press Start in "
            "TotalTrainTool to try again.")


MAX_BOOT_DELAY_S = 600


def clamp_boot_delay(value: object) -> int:
    """The start-up delay (seconds after Windows sign-in) as a whole number from 0 to 600; anything odd is 0."""
    try:
        return max(0, min(MAX_BOOT_DELAY_S, int(float(value))))   # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0
