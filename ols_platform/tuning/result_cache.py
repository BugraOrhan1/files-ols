"""Made tunes and refusals of an uploaded file, kept on disk.

Opening a file checks every candidate tuning, a full generation each (seconds
to a minute). Opening the same file again (another try, the other read of
the same car) gives the same answers as long as the library version, the
code, the checksum rules and the options are the same: those are all in the
key. A tune is stored as its changes against the file, so it is small.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

CACHE_DIR = Path("cache") / "results"
MAX_FILES = 3000  # oldest removed beyond this


@lru_cache(maxsize=1)
def code_stamp() -> str:
    """Changes with every build (frozen app) or every source edit (development)."""

    if getattr(sys, "frozen", False):
        target = Path(sys.executable)
        stat = target.stat()
        return f"exe:{stat.st_mtime_ns}:{stat.st_size}"
    here = Path(__file__).resolve().parent
    return "src:" + hashlib.sha1("|".join(
        f"{p.name}:{p.stat().st_mtime_ns}" for p in sorted(here.glob("*.py"))).encode()).hexdigest()


def key(data: bytes, profile: str, package_id: str, contracts: dict | None, options: dict[str, Any]) -> str:
    text = json.dumps([hashlib.sha256(data).hexdigest(), profile, package_id, code_stamp(),
                       sorted((contracts or {}).items()), sorted(options.items())], default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _diff(data: bytes, output: bytes) -> list[list[Any]]:
    runs, start = [], None
    for i, (a, b) in enumerate(zip(data, output)):
        if a != b:
            if start is None:
                start = i
        elif start is not None:
            runs.append([start, output[start:i].hex()])
            start = None
    if start is not None:
        runs.append([start, output[start:].hex()])
    return runs


def load(root: Path, name: str, data: bytes):
    """The stored GenerationResult or GenerationRejected, or None."""

    from .generate import GenerationRejected, GenerationResult

    path = Path(root) / CACHE_DIR / f"{name}.json.gz"
    try:
        stored = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError, EOFError):
        return None
    if stored.get("kind") == "rejected":
        return GenerationRejected(stored["code"], stored["message"])
    fields = stored["result"]
    output = bytearray(data)
    for start, hex_bytes in stored["diff"]:
        new = bytes.fromhex(hex_bytes)
        output[start:start + len(new)] = new
    if hashlib.sha256(output).hexdigest() != fields["output_sha256"]:
        return None
    fields["allowed_ranges"] = [tuple(r) for r in fields["allowed_ranges"]]
    return GenerationResult(output=bytes(output), **fields)


def save(root: Path, name: str, data: bytes, outcome) -> None:
    from .generate import GenerationRejected

    if isinstance(outcome, GenerationRejected):
        stored: dict[str, Any] = {"kind": "rejected", "code": outcome.code, "message": outcome.message}
    else:
        if len(outcome.output) != len(data):
            return
        fields = {k: v for k, v in vars(outcome).items() if k != "output"}
        stored = {"kind": "result", "result": fields, "diff": _diff(data, outcome.output)}
    folder = Path(root) / CACHE_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"{name}.tmp"
        tmp.write_bytes(gzip.compress(json.dumps(stored, default=str).encode("utf-8")))
        tmp.replace(folder / f"{name}.json.gz")
        files = list(folder.glob("*.json.gz"))
        if len(files) > MAX_FILES:
            files.sort(key=lambda p: p.stat().st_mtime)
            for old in files[:len(files) - MAX_FILES]:
                old.unlink(missing_ok=True)
    except OSError:
        pass  # a cache: never a reason to fail
