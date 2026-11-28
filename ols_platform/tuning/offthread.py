"""Disk reads away from the window.

The library lives on an external USB disk. When that disk stalls, a read can
wait for minutes; done on the window's own thread, the whole app stops
responding (seen on 28-11-2026: more than seven hours "Not responding").
``OffThread`` runs one read at a time in a worker thread, skips new requests
while one is still waiting, and says how long it has been waiting so the
window can tell the user instead of freezing.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable


class OffThread:
    def __init__(self, post: Callable[[Callable, Any, Exception | None], None], inline: bool = False) -> None:
        """``post(done, result, error)`` hands the outcome back to the window
        thread; ``inline`` runs at once (tests without a main loop)."""

        self._post = post
        self._inline = inline
        self._lock = threading.Lock()
        self._started: float | None = None

    def submit(self, func: Callable[[], Any], done: Callable[[Any, Exception | None], None]) -> bool:
        """Start ``func``; False (nothing started) while the previous one still waits."""

        with self._lock:
            if self._started is not None:
                return False
            self._started = time.monotonic()

        def work() -> None:
            try:
                result, error = func(), None
            except Exception as exc:  # handed to done()
                result, error = None, exc
            finally:
                with self._lock:
                    self._started = None
            self._post(done, result, error)

        if self._inline:
            work()
        else:
            threading.Thread(target=work, daemon=True, name="schijf-lezen").start()
        return True

    def waiting(self) -> float:
        """Seconds the current read has been waiting (0 when idle)."""

        with self._lock:
            return 0.0 if self._started is None else time.monotonic() - self._started


def stall_text(seconds: float, threshold: float = 15.0) -> str:
    if seconds < threshold:
        return ""
    minutes = int(seconds // 60)
    since = f"{minutes} min" if minutes else f"{int(seconds)} s"
    return (f"De bibliotheekschijf reageert niet (al {since}). De app wacht daarop en blijft bruikbaar; "
            "als dit lang duurt: controleer of de USB-schijf aangesloten is.")
