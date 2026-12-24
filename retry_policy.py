"""Retry timing for the capture connections (LocoNetOverTcp, USB, WiThrottle).

When a source is not there yet (for example JMRI is still starting after a Windows sign-in) the program tries
again every few seconds. After a fixed window it tells the user, then keeps trying at a slower rate until it
connects or the user presses Stop, so an unattended PC recovers by itself. Pure logic, no network, so it can be
unit tested with a fake clock. Retrying only re-opens a read-only connection; it never sends anything.
"""
import time
from dataclasses import dataclass
from typing import Callable

RETRY_INTERVAL_S = 5.0       # wait between attempts
RETRY_WINDOW_S = 300.0       # after this long (5 minutes) say so and slow down
SLOW_FACTOR = 6              # slower interval afterwards: 6 x 5 s = every 30 s
LOG_EVERY = 10               # log the first failure, then every 10th attempt


@dataclass
class RetryDecision:
    attempt: int             # failures so far in this outage (1 = first)
    elapsed: float           # seconds since the first failure in this outage
    slow: bool               # True once the window is used up: retrying continues, less often
    announce: bool           # True on the one failure where the window ran out (tell the user)
    log_it: bool             # True when this failure should be written to the program log
    wait: float              # seconds to wait before the next attempt


class RetryWindow:
    def __init__(self, interval: float = RETRY_INTERVAL_S, window: float = RETRY_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.interval = float(interval)
        self.window = float(window)
        self._clock = clock
        self.reset()

    def reset(self) -> None:
        """A connection succeeded: the next failure starts a fresh window."""
        self._first = None
        self._announced = False
        self.attempts = 0

    def failure(self) -> RetryDecision:
        now = self._clock()
        if self._first is None:
            self._first = now
        self.attempts += 1
        elapsed = now - self._first
        slow = elapsed >= self.window
        announce = slow and not self._announced
        self._announced = self._announced or slow
        log_it = announce or self.attempts == 1 or self.attempts % LOG_EVERY == 0
        return RetryDecision(self.attempts, elapsed, slow, announce, log_it,
                             self.interval * (SLOW_FACTOR if slow else 1))


def window_text(seconds: float = RETRY_WINDOW_S) -> str:
    m = seconds / 60.0
    return f"{int(m)} minute{'s' if int(m) != 1 else ''}" if abs(m - int(m)) < 1e-9 else f"{int(seconds)} seconds"


def waiting_status(what: str, slow: bool = False) -> str:
    """Constant text (no attempt count) so the program log records each change once, not every attempt."""
    every = int(RETRY_INTERVAL_S * (SLOW_FACTOR if slow else 1))
    return f"Waiting for {what} (trying every {every} s)"


def long_outage_message(what: str, window: float = RETRY_WINDOW_S) -> str:
    return (f"Still no {what} after {window_text(window)}. TotalTrainTool keeps trying every "
            f"{int(RETRY_INTERVAL_S * SLOW_FACTOR)} seconds; press Stop to end.")


MAX_BOOT_DELAY_S = 600


def clamp_boot_delay(value: object) -> int:
    """The start-up delay (seconds after Windows sign-in) as a whole number from 0 to 600; anything odd is 0."""
    try:
        return max(0, min(MAX_BOOT_DELAY_S, int(float(value))))   # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0
