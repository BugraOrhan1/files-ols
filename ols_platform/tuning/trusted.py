"""Gearbox tunes of a tuner the user trusts come first where they fit exactly.

The user, 17 Dec 2026: the DSG tunes of FCF are proven good, learn from them. Compared, his DQ381 Stage 1 is one
set-up: the same 34 changes with the same values on every software number. Two things were measured on 464 DQ381
originals:

* placed freely it found all its places on 71 files, but on 50 of those in another order than in his own file:
  changes landed on other maps. So nothing is moved or recalculated here: every change stands at the same place
  on the same factory bytes, or nothing is made.
* the program code of these files is stored encrypted and differs per read, so two reads of one software number
  look 8 % alike. Their settings area is 99.8-99.99 % the same; that is what is compared.
"""

from __future__ import annotations

import math
import re
import sqlite3
from pathlib import Path
from typing import Any

TRUSTED = (("FCF", re.compile(r"(?i)\bFCF\b")),)  # the tuner's name as it stands in the version name
GEARBOX_TUNE = re.compile(r"(?i)\b(?:TCU|DSG)\b")
LEFT_OUT = re.compile(r"(?i)max ?rpm|n-?max|limiter|[do]pf|egr|adblue|cat|dtc|launch|\blc\b")
PROFILES = ("stage1", "stage2")
AREA_ALIKE = 0.99         # of the settings area around the changes, at the same places
_SOFTWARE = re.compile(rb"0[0-9A-Z]{2}300\d{3}[A-Z]{0,2}")  # Volkswagen gearbox software, e.g. 0GC300020D


def tuner_of(version_name: str) -> str | None:
    """The trusted tuner of this gearbox version, None for any other version."""

    name = version_name or ""
    if not GEARBOX_TUNE.search(name) or LEFT_OUT.search(name):
        return None
    return next((tuner for tuner, pattern in TRUSTED if pattern.search(name)), None)


def software_numbers(data: bytes) -> set[bytes]:
    return set(_SOFTWARE.findall(data))


def examples(package, profile: str) -> list[dict[str, Any]]:
    """The trusted examples of this tuning: {tuner, entry, pair, original}; read once per package."""

    from .audit import rejected
    from .library import load_pair
    from .package import known_pair_edits
    from .transfer import store_root_of

    cache = getattr(package, "_trusted_cache", None)
    if cache is None:
        cache = {}
        try:
            package._trusted_cache = cache
        except AttributeError:
            pass
    if profile in cache:
        return cache[profile]
    out: list[dict[str, Any]] = []
    root = store_root_of(package)
    db = Path(root) / "library.sqlite3" if root else None
    if db is not None and db.exists() and profile in PROFILES:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        try:
            where = " OR ".join("tuned_version_name LIKE ?" for _ in TRUSTED)
            rows = connection.execute(
                f"SELECT pair_id, original_sha256, tuned_version_name FROM pairs WHERE profile = ? AND ({where})"
                " ORDER BY pair_id", (profile, *(f"%{name}%" for name, _ in TRUSTED))).fetchall()
        finally:
            connection.close()
        refused = rejected(root)
        rows = [(pair_id, sha, tuner_of(name)) for pair_id, sha, name in rows
                if tuner_of(name) and pair_id not in refused]
        wanted = {sha for _, sha, _ in rows}
        entries = {e["original_sha256"]: e for e in package.fingerprints() if e["original_sha256"] in wanted}
        for pair_id, sha, tuner in rows:
            entry = entries.get(sha)
            if entry is None:
                continue
            try:  # from the library itself: the package keeps only some tunes per original
                known = load_pair(Path(root), pair_id)
            except (OSError, ValueError, KeyError):
                continue
            edits = known_pair_edits(known)
            if edits:
                out.append({"tuner": tuner, "entry": entry, "original": known.original, "pair": {
                    "pair_id": pair_id, "project_name": known.record.get("project_name", ""),
                    "original_sha256": sha, "tuned_sha256": known.record.get("tuned_sha256"),
                    "tuned_version_name": known.record.get("tuned_version_name", ""), "edits": edits}})
    cache[profile] = out
    return out


def area_alike(data: bytes, original: bytes, edits: list[list[Any]]) -> float:
    """Share of equal bytes between the first and the last change, rounded down: 99.99 % is never 100 %."""

    start, end = min(e[0] for e in edits), max(e[0] + len(e[1]) // 2 for e in edits)
    a, b = data[start:end], original[start:end]
    if not a or len(a) != len(b):
        return 0.0
    return math.floor(sum(x == y for x, y in zip(a, b)) / len(a) * 1000) / 1000


def transfer_trusted(data: bytes, profile: str, package, skip: set[str] | None = None,
                     ) -> dict[str, Any] | None:
    """The trusted tuner's own tune for this gearbox file as a transfer result, None when none fits exactly."""

    import hashlib

    if profile not in PROFILES:
        return None
    best = None
    for example in examples(package, profile):
        entry, edits = example["entry"], example["pair"]["edits"]
        if entry["original_sha256"] in (skip or ()) or any(
                data[e[0]:e[0] + len(e[1]) // 2] != bytes.fromhex(e[1]) for e in edits):
            continue
        alike = area_alike(data, example["original"], edits)
        if alike >= AREA_ALIKE and (best is None or alike > best[0]):
            best = (alike, example)
    if best is None:
        return None
    alike, example = best
    entry, edits = example["entry"], example["pair"]["edits"]
    output, placed = bytearray(data), []
    for edit in edits:
        start, tuned = edit[0], bytes.fromhex(edit[2])
        placed.append({"start": start, "end": start + len(tuned), "donor_start": start, "how": "zelfde plek",
                       "changed_bytes": sum(a != b for a, b in zip(tuned, data[start:start + len(tuned)]))})
        output[start:start + len(tuned)] = tuned
    same_file = data == example["original"]
    donor = dict(entry, similarity=1.0 if same_file else min(alike, 0.999), trusted=example["tuner"],
                 same_offset_similarity=1.0 if same_file else 0.0, cross_size=len(example["original"]) != len(data),
                 same_number=software_numbers(data) == software_numbers(example["original"]) != set())
    return {"status": "ok", "donor": donor, "pair": example["pair"], "output": bytes(output), "placed": placed,
            "missing": [], "coverage": 1.0, "integrity_fields": [], "attested": None, "attested_against_donor": False,
            "output_sha256": hashlib.sha256(output).hexdigest()}


def preferred(data: bytes, profile: str, package, outcome: dict[str, Any], skip: set[str] | None = None,
              ) -> dict[str, Any]:
    """``outcome`` of all examples, or the trusted tuner's tune where it may come first.

    Not instead of a refusal because the file is tuned already, a tune that drove on this very car, or a tune of
    exactly this software when the trusted one is of another software number."""

    from .transfer import same_software

    if outcome["status"] != "ok" and outcome.get("code") in ("already_tuned", "partially_tuned", "possibly_tuned"):
        return outcome
    if outcome["status"] == "ok" and outcome["donor"].get("car_proven"):
        return outcome
    trusted = transfer_trusted(data, profile, package, skip)
    if trusted is None or (outcome["status"] == "ok" and same_software(outcome["donor"])
                           and not (trusted["donor"]["same_number"] or same_software(trusted["donor"]))):
        return outcome
    return trusted


def instead(data: bytes, profile: str, package, version_name: str) -> dict[str, Any] | None:
    """The trusted tune to use instead of another tuner's tune of exactly this file: only of the same software
    number, and not where a tune drove on this very car."""

    import hashlib

    from .audit import proven_for
    from .transfer import store_root_of

    if tuner_of(version_name):
        return None
    chosen = transfer_trusted(data, profile, package)
    if chosen is None or not chosen["donor"]["same_number"]:
        return None
    return None if proven_for(store_root_of(package), hashlib.sha256(data).hexdigest(), profile) else chosen
