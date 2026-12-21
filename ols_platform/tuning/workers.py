"""Tunings made in worker processes, so the choices of one file are tried on several cores at once.

One Python process uses one core for this work. Each worker loads the library package itself (several GB),
so the number of workers follows from the memory of the PC. The answer of a worker is exactly what
``generate`` gives in the app itself: the same code on the same package."""

from __future__ import annotations

import copy
import os
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path
from typing import Any, Callable

GB_PER_WORKER = 10   # measured 5 Dec 2026: a loaded package with its indexes is 6-9 GB
GB_KEPT_FREE = 28    # the app itself, the learner and Windows
MAX_WORKERS = 3     # the rest of the memory is for practising: together about eight processes fit in 96 GB

_STATE: dict[str, Any] = {}


def total_memory_gb() -> float:
    try:
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in ("total", "free", "page_total", "page_free", "virtual_total",
                                                        "virtual_free", "extended")]

        status = Status()
        status.length = ctypes.sizeof(Status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.total / 2 ** 30
    except Exception:  # noqa: BLE001 - not Windows, or not allowed: no workers rather than a guess
        return 0.0


def sensible_workers(memory_gb: float | None = None, cores: int | None = None) -> int:
    """How many workers this PC can hold: 0 on a small PC (the app then works as before)."""

    memory = total_memory_gb() if memory_gb is None else memory_gb
    cores = cores or os.cpu_count() or 1
    return max(0, min(MAX_WORKERS, int((memory - GB_KEPT_FREE) // GB_PER_WORKER), cores // 2))


# ----- inside a worker -------------------------------------------------------------------------------------
def _init(root: str) -> None:
    from .package import PackageStore

    _STATE["store"] = PackageStore(Path(root))
    _STATE["package"] = None


def _package(package_id: str):
    package = _STATE.get("package")
    if package is None or package["package_id"] != package_id:
        from .transfer import prepare

        _STATE["package"] = None  # the old one goes first: two do not fit
        package = _STATE["store"].load_active()
        if package is None or package["package_id"] != package_id:
            return None
        prepare(package)
        _STATE["package"] = package
    return package


def _warm(package_id: str, hold: float) -> bool:
    ready = _package(package_id) is not None
    time.sleep(hold)  # keeps this worker busy, so the next warm-up starts another worker
    return ready


def _make(data: bytes, profile: str, package_id: str, contracts: dict | None, options: dict[str, Any]):
    from .generate import GenerationRejected, generate

    package = _package(package_id)
    if package is None:
        return ("stale",)
    try:
        return ("ok", generate(data, profile, package, contracts, **options))
    except GenerationRejected as exc:
        return ("no", exc.code, exc.message, exc.details)


# ----- in the app ------------------------------------------------------------------------------------------
class ChoicePool:
    """``make`` gives what ``generate`` gives; ``ahead`` starts choices before they are asked for."""

    def __init__(self, root: Path | str, size: int, log=None) -> None:
        self.root, self.size, self.log = str(root), max(0, size), log
        self.pool: ProcessPoolExecutor | None = None
        self.package_id: str | None = None
        self.warm = 0
        self.asked: dict[str, Future] = {}
        self.lock = threading.Lock()

    def start(self, package_id: str) -> None:
        """Start the workers (or let them load a new package version); returns at once."""

        if self.size < 1 or not package_id:
            return
        with self.lock:
            if self.pool is None:
                self.pool = ProcessPoolExecutor(self.size, initializer=_init, initargs=(self.root,))
            if package_id == self.package_id:
                return
            self.package_id, self.warm, self.asked = package_id, 0, {}
            pool = self.pool

        def count(future: Future, wanted: str = package_id) -> None:
            if not future.cancelled() and future.exception() is None and future.result() and wanted == self.package_id:
                self.warm += 1
                if self.log and self.warm == self.size:
                    self.log.info("Rekenhulpen klaar: %d processen hebben de bibliotheek geladen", self.size)

        for _ in range(self.size):
            pool.submit(_warm, package_id, 3.0).add_done_callback(count)

    def ready(self, package_id: str) -> bool:
        return self.pool is not None and self.package_id == package_id and self.warm >= 1

    def coming(self, package_id: str) -> bool:
        """The workers are still loading this version."""

        return self.size > 0 and self.pool is not None and not self.ready(package_id)

    def stop(self) -> None:
        with self.lock:
            pool, self.pool, self.package_id, self.warm = self.pool, None, None, 0
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    def _key(self, data: bytes, profile: str, package_id: str, contracts: dict | None, options: dict[str, Any]) -> str:
        from . import result_cache

        return result_cache.key(data, profile, package_id, contracts, options, root=self.root)

    def ahead(self, data: bytes, profile: str, package_id: str, contracts: dict | None,
              options: dict[str, Any]) -> Future | None:
        """Start making this choice; None when the workers are not ready (the caller then makes it itself)."""

        if not self.ready(package_id):
            return None
        key = self._key(data, profile, package_id, contracts, options)
        with self.lock:
            future = self.asked.get(key)
            if future is None and self.pool is not None:
                while len(self.asked) > 600:
                    self.asked.pop(next(iter(self.asked)))
                try:
                    future = self.asked[key] = self.pool.submit(_make, data, profile, package_id, contracts, options)
                except RuntimeError:  # the pool broke (a worker died): the app goes on without it
                    self.pool, self.warm = None, 0
                    return None
        return future

    def make(self, data: bytes, profile: str, package_id: str, contracts: dict | None, options: dict[str, Any],
             fallback: Callable[[], Any], keep: bool = True):
        """The result of ``generate`` (or its GenerationRejected), from a worker when one is ready.
        ``keep=False``: nobody will ask for it again, so it does not stay in memory."""

        from .generate import GenerationRejected

        future = self.ahead(data, profile, package_id, contracts, options)
        if future is None:
            return fallback()
        if not keep:
            with self.lock:
                self.asked.pop(self._key(data, profile, package_id, contracts, options), None)
        try:
            answer = future.result()
        except Exception as exc:  # noqa: BLE001 - a dead worker or a result that could not be sent back
            if self.log:
                self.log.warning("Rekenhulp gaf geen antwoord (%s); de app rekent zelf", exc)
            with self.lock:
                self.asked.pop(self._key(data, profile, package_id, contracts, options), None)
            return fallback()
        if answer[0] == "ok":
            return copy.deepcopy(answer[1])  # every asker its own: a result gets notes added later
        if answer[0] == "no":
            raise GenerationRejected(answer[1], answer[2], answer[3])
        return fallback()
