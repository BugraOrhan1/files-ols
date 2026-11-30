"""Loose example pairs: an original and a tune as plain .bin files in one
folder, without a WinOLS project.

The library folder ``voorbeelden`` is scanned as the source "Voorbeelden".
Each file whose name names a tune (``classify_profile``: stage 1, pop & bang,
...) is paired with the file in the folder that it differs least from: same
size, the same identification strings (software stamp, part numbers), and at
most 10% of the bytes changed (as for WinOLS versions). Files
whose name names nothing are only candidates for originals. Tunes with
emission or fault-code removal in their name are not learned.

The ECU family and identity come from the bytes (``ecu_fingerprint``), since
there is no WinOLS project data. Pairs sharing an original count as one
project, so practice hides them together.

The files are only read, never changed or run.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .ecu_fingerprint import extract_identifiers
from .identity import learn_identity
from .learn import TrainingPair, diff_regions
from .maps import EMISSION_PARTS
from .ols_versions import classify_profile
from .package import normalize_family_label

FOLDER = "voorbeelden"
SOURCE_KEY = "Voorbeelden"
NOT_LEARNED = EMISSION_PARTS | {"dtc_off"}
MAX_FRACTION = 0.10
_BLOCK = 4096
# Identification strings (software stamps such as R4C9L8S8BQCUW1, part numbers): a tune
# keeps them, while two software versions can differ in only 0.4% of their bytes.
_ID_STRING = re.compile(rb"(?<![A-Za-z0-9])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{10,24}(?![A-Za-z0-9])")


def id_strings(data: bytes) -> frozenset[bytes]:
    # repeating table bytes such as '3S3S3S3S3S3S' look like text but are map data a tune may change
    return frozenset(s for s in _ID_STRING.findall(data) if len(set(s)) >= 5)


def examples_source(store_root: Path) -> dict[str, Path]:
    """{'Voorbeelden': <root>/voorbeelden} when that folder exists, else {}."""

    folder = Path(store_root) / FOLDER
    return {SOURCE_KEY: folder} if folder.is_dir() else {}


def _differing(a: bytes, b: bytes, limit: int) -> int:
    """Number of differing bytes, or limit + 1 as soon as there are more."""

    count = 0
    for base in range(0, len(a), _BLOCK):
        x, y = a[base:base + _BLOCK], b[base:base + _BLOCK]
        if x == y:
            continue
        count += sum(1 for i in range(len(x)) if x[i] != y[i])
        if count > limit:
            return limit + 1
    return count


def find_pairs(folder: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Planned pairs ``{"original", "tuned", "profile"}`` and the tunes that were not paired (with why)."""

    files = sorted((p for p in Path(folder).rglob("*") if p.is_file() and p.suffix.lower() == ".bin"),
                   key=lambda p: str(p).lower())
    named = [(p, classify_profile(p.stem)) for p in files]
    tunes = [(p, prof) for p, prof in named if prof not in ("original", "other")]
    bases = [p for p, prof in named if prof in ("original", "other")]
    size_of = {p: p.stat().st_size for p in files}
    cache: dict[Path, bytes] = {}

    def data(path: Path) -> bytes:
        if path not in cache:
            cache[path] = path.read_bytes()
        return cache[path]

    planned: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for tuned, profile in tunes:
        if NOT_LEARNED.intersection(profile.split("+")):
            skipped.append({"file": tuned.name, "reason": "emissie- of foutcode-uitschakeling wordt niet geleerd"})
            continue
        ids = id_strings(data(tuned))
        candidates = [b for b in bases if size_of[b] == size_of[tuned] and id_strings(data(b)) == ids]
        limit = int(size_of[tuned] * MAX_FRACTION)
        best, best_diff = None, limit + 1
        for base in candidates:
            diff = _differing(data(base), data(tuned), min(limit, best_diff))
            if 0 < diff < best_diff:
                best, best_diff = base, diff
        if best is None:
            skipped.append({"file": tuned.name, "reason": "geen origineel met dezelfde software in de map"})
            continue
        planned.append({"original": str(best), "tuned": str(tuned), "profile": profile})
    return planned, skipped


def _metadata(image: bytes) -> dict[str, str]:
    """Identity fields from the bytes: first hit per field (ECU family, Bosch numbers)."""

    meta: dict[str, str] = {}
    for item in extract_identifiers(image):
        if item.field in ("ecu_type", "sw_number", "hw_number") and item.field not in meta:
            meta[item.field] = item.raw
    return meta


def build_pair(original: bytes, tuned: bytes, profile: str, name: str) -> TrainingPair:
    """A training pair from two images (``name``: the tune's file name)."""

    meta = _metadata(original)
    identity = learn_identity(meta, original)
    original_sha = hashlib.sha256(original).hexdigest()
    tuned_sha = hashlib.sha256(tuned).hexdigest()
    family_label = identity["ecu_type"][0] if "ecu_type" in identity else "onbekend"
    family_key = f"{normalize_family_label(family_label)}|{len(original)}"
    variant_key = "|".join(f"{k}={'+'.join(v)}" for k, v in sorted(identity.items()) if k != "ecu_type")
    if not variant_key:  # only the family is known: reachable through similarity, keyed by its own original
        variant_key = "zonder-id|" + original_sha[:12]
    differing = sum(e - s for s, e in diff_regions(original, tuned, 0))
    return TrainingPair(
        pair_id=hashlib.sha256(f"{original_sha}:{tuned_sha}".encode()).hexdigest()[:16],
        family_key=family_key, variant_key=variant_key, identity=identity,
        original=original, tuned=tuned, profile=profile, maps=[],
        record={
            "project_name": name,
            "project_sha256": original_sha,  # tunes of one original form one project
            "original_slot": 0,
            "tuned_slot": 1,
            "original_version_name": "Origineel",
            "tuned_version_name": Path(name).stem,
            "checksum_note": "",
            "checksum_state": "unknown",
            "original_sha256": original_sha,
            "tuned_sha256": tuned_sha,
            "lineage": original_sha,
            "read_method": "losse bin-bestanden",
            "read_form": "",
            "import_file": "",
            "memory_layout": f"single image, {len(original)} bytes, file offset = image offset",
            "ecu_type": meta.get("ecu_type", ""),
            "ecu_manufacturer": "",
            "hw_number": meta.get("hw_number", ""),
            "hw_code": "",
            "sw_number": meta.get("sw_number", ""),
            "vehicle": "",
            "evidence": ["loose_bin_pair_same_size", f"differing_bytes={differing} ({differing / len(original):.3%})"],
        },
    )


def check_pair(original: bytes, tuned: bytes) -> str | None:
    """Why the two images are not a pair, or None."""

    if len(original) != len(tuned):
        return "Tune heeft een andere lengte dan het origineel."
    if id_strings(original) != id_strings(tuned):
        return "Software-identificatie verschilt tussen origineel en tune."
    differing = sum(e - s for s, e in diff_regions(original, tuned, 0))
    if differing == 0:
        return "Tune is identiek aan het origineel."
    if differing / len(original) > MAX_FRACTION:
        return f"{differing / len(original):.1%} van de bytes verschilt: geen kalibratiebewerking."
    return None
