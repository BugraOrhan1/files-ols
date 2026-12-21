"""Loose example pairs: an original and a tune as plain .bin files in one
folder, without a WinOLS project.

The library folder ``voorbeelden`` is scanned as the source "Voorbeelden".
Each file whose name names a tune (``classify_profile``: stage 1, pop & bang,
...) is paired with the file in the folder that it differs least from: same
size, the same identification strings (software stamp, part numbers), and at
most 10% of the bytes changed (as for WinOLS versions). Unlabelled files need
identification evidence, and names suggesting edits are excluded. A named
emission-off tune may also name DTC removal; standalone DTC-only
examples are not learned.

The ECU family and identity come from the bytes (``ecu_fingerprint``), since
there is no WinOLS project data. Pairs sharing an original count as one
project, so practice hides them together.

The files are only read, never changed or run.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from .ecu_fingerprint import extract_identifiers
from .identity import learn_identity
from .learn import TrainingPair, diff_regions
from .maps import EMISSION_PARTS
from .ols_versions import classify_profile, suspect_original
from .package import normalize_family_label

FOLDER = "voorbeelden"
SOURCE_KEY = "Voorbeelden"
NOT_LEARNED = {"dtc_off"}
MAX_FRACTION = 0.10
_BLOCK = 4096
# Identification strings (software stamps such as R4C9L8S8BQCUW1, part numbers): a tune
# keeps them, while two software versions can differ in only 0.4% of their bytes.
_ID_STRING = re.compile(rb"(?<![A-Za-z0-9])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{10,24}(?![A-Za-z0-9])")


def id_strings(data: bytes) -> frozenset[bytes]:
    # repeating table bytes such as '3S3S3S3S3S3S' look like text but are map data a tune may change
    return frozenset(s for s in _ID_STRING.findall(data) if len(set(s)) >= 5)


def _replaced_by_id(data: bytes, other: bytes, token: bytes, other_ids: frozenset[bytes]) -> bool:
    """Somewhere ``token`` stands in ``data``, ``other`` has another identification string."""

    start = data.find(token)
    while start >= 0:
        for found in _ID_STRING.finditer(other, max(0, start - 1), start + len(token) + 1):
            if found.group(0) in other_ids and found.start() < start + len(token) and found.end() > start:
                return True
        start = data.find(token, start + 1)
    return False


def same_software(original: bytes, tuned: bytes) -> bool:
    """The same identification strings in both, apart from map bytes that happen to read as text.

    A tune can rewrite a table whose bytes look like 'KGFIKJA941'; then the tune has no other
    identification string at that place. Another software version has one there (R4C9L8S8BQBYW1
    instead of R4C9L8S8BQCUW1), or a differing string of the same length and kind elsewhere."""

    a, b = id_strings(original), id_strings(tuned)
    only_a, only_b = a - b, b - a
    if any(_replaced_by_id(original, tuned, t, b) for t in only_a):
        return False
    if any(_replaced_by_id(tuned, original, t, a) for t in only_b):
        return False
    return not any(len(x) == len(y) and x[:4] == y[:4] for x in only_a for y in only_b)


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


IMAGE_EXTENSIONS = {".bin", ".ori", ".org", ".original", ".mod", ".tun"}
_EXTENSION = re.compile(r"\.[a-z0-9]{1,4}")


def _is_image(path: Path) -> bool:
    """A .bin (or .ori, ...) file, or a name without a real extension ('bmw876', 'MED17.7.7 Bench')."""

    ext = path.suffix.lower()
    return ext in IMAGE_EXTENSIONS or not _EXTENSION.fullmatch(ext)


def _name(path: Path) -> str:
    return path.stem if path.suffix.lower() in IMAGE_EXTENSIONS else path.name


def _base_rank(path: Path, profile: str) -> int | None:
    name = _name(path)
    ext = path.suffix.lower()
    if ext in {".mod", ".tun"} or suspect_original(name):
        return None
    if profile == "original" or ext in {".ori", ".org", ".original"} or re.search(
            r"\b(?:ori|org|original|origineel|orginal|stock|factory|serie|standard)\b", name.replace("_", " "), re.I):
        return 0
    return 1


def pair_key(original_sha: str, tuned_sha: str) -> str:
    return hashlib.sha256(f"{original_sha}:{tuned_sha}".encode()).hexdigest()[:16]


def find_pairs(folder: Path, *, known_tune: Callable[[str], bool] | None = None,
               max_file_bytes: int = 1 << 30) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Prefer a valid local base. An ambiguous best match is never resolved by guessing."""
    files = sorted((p for p in Path(folder).rglob("*") if p.is_file() and _is_image(p)),
                   key=lambda p: str(p).lower())
    planned: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    bases = defaultdict(list)
    tunes = []
    modified = set()

    def skip(path: Path, reason: str) -> None:
        skipped.append({"file": path.name, "path": str(path), "reason": reason})

    # Bound image memory even for large archives. Read identifiers and hash once per file.
    @lru_cache(maxsize=8)
    def data(path: Path) -> bytes:
        return path.read_bytes()

    @lru_cache(maxsize=None)
    def digest(path: Path) -> str:
        return hashlib.sha256(data(path)).hexdigest()

    @lru_cache(maxsize=None)
    def identifiers(path: Path) -> frozenset[bytes]:
        return id_strings(data(path))

    for path in files:
        size = path.stat().st_size
        if not 0 < size <= max_file_bytes:
            skip(path, "leeg of te groot")
            continue
        profile = classify_profile(_name(path))
        if profile not in ("original", "other"):
            modified.add(digest(path))
            tunes.append((path, profile, size))
        else:
            rank = _base_rank(path, profile)
            if rank is None:
                modified.add(digest(path))
                skip(path, "naam wijst op een bewerking of afgekeurde versie; geen origineel")
            else:
                bases[size].append((path, rank))

    @lru_cache(maxsize=None)
    def usable(path: Path) -> bool:
        sha = digest(path)
        return sha not in modified and not (known_tune and known_tune(sha))

    for tuned, profile, size in tunes:
        parts = set(profile.split("+"))
        if NOT_LEARNED.intersection(parts) and not EMISSION_PARTS.intersection(parts):
            skip(tuned, "foutcode-uitschakeling wordt niet geleerd")
            continue
        # A local file only wins once it passes *all* checks, including the distance limit.
        groups = defaultdict(list)
        for base, rank in bases[size]:
            groups[base.parent != tuned.parent, rank].append(base)
        limit = int(size * MAX_FRACTION)
        best, best_diff, ambiguous = None, limit + 1, False
        for group in sorted(groups):
            for base in groups[group]:
                if not usable(base):
                    continue
                a, b = identifiers(base), identifiers(tuned)
                if group[1] and not a.intersection(b) and not re.search(
                        r"\b(?:obd|bench|boot|read|uitlezing)\b", _name(base).replace("_", " "), re.I):
                    continue
                if a != b and not same_software(data(base), data(tuned)):
                    continue
                diff = _differing(data(base), data(tuned), min(limit, best_diff))
                if 0 < diff < best_diff:
                    best, best_diff, ambiguous = base, diff, False
                elif best is not None and diff == best_diff and digest(base) != digest(best):
                    ambiguous = True
            if best is not None:
                break
        if best is None:
            skip(tuned, "geen origineel met dezelfde software en voldoende bewijs binnen de verschilgrens")
        elif ambiguous:
            skip(tuned, "meerdere verschillende originelen passen even goed")
        else:
            planned.append({"original": str(best), "tuned": str(tuned), "profile": profile,
                            "original_sha256": digest(best), "tuned_sha256": digest(tuned)})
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
        pair_id=pair_key(original_sha, tuned_sha),
        family_key=family_key, variant_key=variant_key, identity=identity,
        original=original, tuned=tuned, profile=profile, maps=[],
        record={
            "project_name": name,
            "project_sha256": original_sha,  # tunes of one original form one project
            "original_slot": 0,
            "tuned_slot": 1,
            "original_version_name": "Origineel",
            "tuned_version_name": _name(Path(name)),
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
    if not same_software(original, tuned):
        return "Software-identificatie verschilt tussen origineel en tune."
    differing = sum(e - s for s, e in diff_regions(original, tuned, 0))
    if differing == 0:
        return "Tune is identiek aan het origineel."
    if differing / len(original) > MAX_FRACTION:
        return f"{differing / len(original):.1%} van de bytes verschilt: geen kalibratiebewerking."
    return None
