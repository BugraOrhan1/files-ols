"""Frozen, versioned tuning packages and the local package store.

Package format v2 (``.olstune``) is a ZIP archive:

* ``manifest.json`` – package id, settings, training selection, families and
  their software variants (identity tokens, size, evidence, statistics) and
  the SHA-256 of every variant file;
* ``variants/<variant_id>.json`` – the learned profile(s), the exact edits of
  every known training pair and the modification zones for one software
  variant.

Generation reads the manifest, selects the variant from identity tokens and
size, and loads only that variant file. This keeps memory bounded when the
library holds thousands of projects.
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .fileio import read_json, write_json
from . import SOFTWARE_VERSION
from .learn import DEFAULT_SETTINGS, TrainingPair, diff_regions, learn_modification_zones, learn_profile

PACKAGE_FORMAT = "ols-tuner-package"
PACKAGE_SCHEMA = 3
PACKAGE_SUFFIX = ".olstune"
MAX_LEARNING_PAIRS = 32  # per variant; all pairs stay available as known pairs
_ZIP_DATE = (2020, 1, 1, 0, 0, 0)
# Measured on 1,500 real variants: level 1 packs 2.6x faster than the default 6, 30 % larger, unpacks as fast.
_ZIP_LEVEL = 1


_ECU_TYPE = re.compile(r"^([A-Z]{2,5})[ _-]*\d")
_MAKERS = {"BOSCH", "DENSO", "TEMIC"}


_NO_NAME = {"", "ONBEKEND", "UNKNOWN", "UNDEFINED", "NODATA", "NO", "NONE", "NA", "X", "XX", "XXX", "--", "..", "/"}
_MAKER_NUMBER = re.compile(
    r"^(BOSCH|SIEMENS|CONTINENTAL|SIEMENS/CONTINENTAL|DELPHI|DENSO|MARELLI|MAGNETI MARELLI|VISTEON|TEMIC|VALEO|"
    r"HITACHI|KEIHIN|DELCO|ACDELCO|MITSUBISHI|MELCO)\b.*\d{3}")


def is_named_label(label: str) -> bool:
    """Whether a family label names an ECU type. 'BOSCH 031471' or '0005' is a
    software number from a project without one, and says nothing about it."""

    text = normalize_family_label(label).upper()
    if text in _NO_NAME or not any(ch.isalpha() for ch in text):
        return False
    # 'BOSCH EDC17C46' does hold a type; 'BOSCH 031471' does not
    return not _MAKER_NUMBER.match(text) or bool(re.search(r"\b(EDC|MED|MEV|MEVD|ME|MG|MD|SID|SIMOS|DCM|CRD|PCR|PPD|MSD|MSV|MSS|EMS|SDI|DDE)\s?\d", text))


def normalize_family_label(label: str) -> str:
    """One spelling per ECU family: WinOLS headers mix 'mg1cs002', 'MG1CS002 ' etc.

    Without this, the same ECU is split into separate families that each learn
    from fewer examples and need their own checksum confirmation.
    """
    cleaned = " ".join(str(label).split())
    if not cleaned or cleaned == "onbekend":
        return "onbekend"
    label = cleaned.upper()
    # 'EDC 17CP44', 'EDC17_CP44' and 'EDC17CP44' are one ECU. Only labels that
    # look like an ECU type are joined; 'BOSCH 0281010082' stays as it is.
    match = _ECU_TYPE.match(label)
    if match and match.group(1) not in _MAKERS:
        label = re.sub(r"(?<=[A-Z0-9])[ _-]+(?=[A-Z0-9])", "", label).replace(";", ".")
        label = re.sub(r"^MDG1(?=M[DG]1)", "", label)
    return label


def contract_for(contracts: dict[str, Any] | None, family_key: str) -> dict[str, Any]:
    """Integrity contract of one family.

    An exact family key wins. Otherwise a rule with wildcards applies, e.g.
    ``MG1*`` (every MG1 family, every read size) or ``EDC17C*|4194304``:
    "this flash tool corrects checksums for these ECUs", recorded once per
    flash tool instead of once per family. The most specific rule (longest
    pattern without wildcards) wins."""

    contracts = contracts or {}
    key = normalize_family_key(family_key)
    if key in contracts:
        return contracts[key]
    label, _sep, size = key.rpartition("|")
    best: tuple[int, dict[str, Any]] | None = None
    for pattern, value in contracts.items():
        if "*" not in pattern and "?" not in pattern:
            continue
        p_label, p_sep, p_size = pattern.rpartition("|")
        if not p_sep:
            p_label, p_size = pattern, "*"
        if not fnmatch.fnmatchcase(label, p_label) or not fnmatch.fnmatchcase(size, p_size):
            continue
        weight = len(pattern.replace("*", "").replace("?", ""))
        if best is None or weight > best[0]:
            best = (weight, dict(value, rule=pattern))
    return best[1] if best else {"contract": "UNKNOWN"}


def normalize_family_key(key: str) -> str:
    """Normalize the label part of a 'label|size' family key."""
    label, sep, size = str(key).rpartition("|")
    return f"{normalize_family_label(label)}|{size}" if sep else normalize_family_label(key)


def default_store_root() -> Path:
    override = os.environ.get("OLS_TUNER_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "OLS Tuner"
    return Path.home() / ".ols-tuner"


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


# The manifest (1 GB) and fingerprints (2 GB) of a large library are parsed
# and hashed in pieces. One json call on all of it holds the interpreter lock
# for up to 7 s, and the app window, loading in another thread, then shows
# "Not responding". The results are byte for byte the same.

def _canonical_digest(obj: Any, depth: int = 2) -> str:
    """sha256 of :func:`_canonical` ``obj``, made piece by piece."""

    digest = hashlib.sha256()
    buffer: list[str] = []
    size = 0

    def emit(text: str) -> None:
        nonlocal size
        buffer.append(text)
        size += len(text)
        if size > 1 << 20:
            digest.update("".join(buffer).encode())
            buffer.clear()
            size = 0

    def walk(value: Any, level: int) -> None:
        if level and isinstance(value, list):
            emit("[")
            for i, item in enumerate(value):
                if i:
                    emit(",")
                walk(item, level - 1)
            emit("]")
        elif level and isinstance(value, dict):
            emit("{")
            for i, key in enumerate(sorted(value)):
                if i:
                    emit(",")
                emit(json.dumps(key, ensure_ascii=True) + ":")
                walk(value[key], level - 1)
            emit("}")
        else:
            emit(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True))

    walk(obj, depth)
    digest.update("".join(buffer).encode())
    return digest.hexdigest()


_DECODER = json.JSONDecoder()
_SPACE = "".join(map(chr, (32, 9, 10, 13)))


def _loads_in_pieces(raw: bytes | str, depth: int = 2) -> Any:
    """json.loads for a large document, element by element (same result)."""

    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw

    def skip(i: int) -> int:
        while i < len(text) and text[i] in _SPACE:
            i += 1
        return i

    def value(i: int, level: int) -> tuple[Any, int]:
        i = skip(i)
        if level and text.startswith("[", i):
            out: list[Any] = []
            i = skip(i + 1)
            if text.startswith("]", i):
                return out, i + 1
            while True:
                item, i = value(i, level - 1)
                out.append(item)
                i = skip(i)
                if text.startswith("]", i):
                    return out, i + 1
                if not text.startswith(",", i):
                    raise ValueError(f"JSON: komma of ] verwacht op positie {i}")
                i += 1
        if level and text.startswith("{", i):
            obj: dict[str, Any] = {}
            i = skip(i + 1)
            if text.startswith("}", i):
                return obj, i + 1
            while True:
                key, i = _DECODER.raw_decode(text, skip(i))
                i = skip(i)
                if not text.startswith(":", i):
                    raise ValueError(f"JSON: dubbele punt verwacht op positie {i}")
                obj[key], i = value(i + 1, level - 1)
                i = skip(i)
                if text.startswith("}", i):
                    return obj, i + 1
                if not text.startswith(",", i):
                    raise ValueError(f"JSON: komma of }} verwacht op positie {i}")
                i += 1
        return _DECODER.raw_decode(text, i)

    result, end = value(0, depth)
    if skip(end) != len(text):
        raise ValueError("JSON: extra gegevens na het document")
    return result


def variant_id_for(family_key: str, variant_key: str) -> str:
    return hashlib.sha256(f"{family_key}\n{variant_key}".encode()).hexdigest()[:12]


EDIT_CONTEXT = 24
FP_SAMPLES = 1024


def known_pair_edits(pair: TrainingPair, gap: int = 4) -> list[list[Any]]:
    """[start, original, tuned, context_before, context_after] (hex) per edit.
    The context bytes let the generator find a map again when it has moved."""

    out = []
    for s, e in diff_regions(pair.original, pair.tuned, gap):
        out.append([s, pair.original[s:e].hex(), pair.tuned[s:e].hex(),
                    pair.original[max(0, s - EDIT_CONTEXT):s].hex(), pair.original[e:e + EDIT_CONTEXT].hex()])
    return out


ANCHOR_COUNT = 64
ANCHOR_SIZE = 16


def anchors(image: bytes) -> bytes:
    """ANCHOR_COUNT informative 16-byte snippets spread over the image; finding
    them anywhere in another file gives a shift-tolerant similarity."""

    out = []
    n = len(image)
    for i in range(ANCHOR_COUNT):
        pos = (i * max(1, n - 4096)) // ANCHOR_COUNT
        limit = min(n - ANCHOR_SIZE, pos + 4096)
        while pos < limit and len(set(image[pos:pos + ANCHOR_SIZE])) < 6:
            pos += 64
        snippet = image[pos:pos + ANCHOR_SIZE]
        if len(snippet) == ANCHOR_SIZE and len(set(snippet)) >= 6:
            out.append(snippet)
    return b"".join(out)


def fingerprint(image: bytes) -> bytes:
    """4 bytes at FP_SAMPLES evenly spread offsets: a cheap same-offset
    similarity measure (comparable to WinOLS' match percentage)."""

    n = max(4, len(image))
    return b"".join(image[(i * (n - 4)) // FP_SAMPLES:(i * (n - 4)) // FP_SAMPLES + 4].ljust(4, b"\0")
                    for i in range(FP_SAMPLES))


class _CompressedBlobs:
    """Variant files of a package under construction: compressed, in one
    temporary file. A large library holds tens of gigabytes of them."""

    def __init__(self) -> None:
        self._file = tempfile.TemporaryFile(prefix="ols-tuner-")
        self._where: dict[str, tuple[int, int]] = {}
        self._from: dict[str, Package] = {}
        self._end = 0
        self._lock = threading.Lock()

    def __setitem__(self, key: str, value: bytes) -> None:
        packed = zlib.compress(value, 1)
        with self._lock:
            self._file.seek(self._end)
            self._file.write(packed)
            self._where[key] = (self._end, len(packed))
            self._end += len(packed)

    def __getitem__(self, key: str) -> bytes:
        start, size = self._where[key]
        with self._lock:
            self._file.seek(start)
            packed = self._file.read(size)
        return zlib.decompress(packed)

    def __len__(self) -> int:
        return len(self._where) + len(self._from)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._from:
            return self._from[key]._read_member(f"variants/{key}.json")
        return self[key] if key in self._where else default

    def take_over(self, package: "Package", variant_id: str) -> None:
        """The file of an unchanged variant: copied from ``package`` as it is packed there."""

        self._from[variant_id] = package

    def packed(self, variant_id: str) -> tuple[zipfile.ZipInfo, bytes] | None:
        package = self._from.get(variant_id)
        return package._packed_member(f"variants/{variant_id}.json") if package is not None else None


VARIANTS_KEPT = 4  # unpacked variants kept in memory at least (was one: 93 loads for one choice, 5 Dec 2026)
VARIANT_BYTES_KEPT = 320_000_000  # ... and more while their JSON together stays below this (unpacked about 4x):
#                                   one file's choices asked 44 variants 268 times and read 189 of those again

class Package:
    """A loaded package: manifest in memory, variant files on demand."""

    def __init__(self, manifest: dict[str, Any], variant_blobs: Any = None,
                 path: Path | None = None, fingerprints: list[dict[str, Any]] | None = None) -> None:
        self.manifest = manifest
        self._blobs = variant_blobs or {}
        self.path = path
        self._cache: dict[str, dict[str, Any]] = {}
        self._fingerprints = fingerprints
        self._members: dict[str, zipfile.ZipInfo] | None = None
        self._sha_of: dict[str, str] | None = None

    def open_directory(self) -> None:
        """Read the archive's list of 200,000 files ahead (6 s, else paid by the first file opened)."""

        if self._members is None and self.path is not None:
            with zipfile.ZipFile(self.path) as archive:
                self._members = {info.filename: info for info in archive.infolist()}

    def _read_member(self, name: str) -> bytes:
        """Read one file of the package. The archive directory (tens of
        thousands of entries) is parsed once; the file itself is not kept
        open, so that Windows can replace or remove it."""

        info, raw = self._packed_member(name)
        return zlib.decompress(raw, -15) if info.compress_type == zipfile.ZIP_DEFLATED else raw

    def _packed_member(self, name: str) -> tuple[zipfile.ZipInfo, bytes]:
        self.open_directory()
        info = self._members[name]
        with open(self.path, "rb") as handle:
            handle.seek(info.header_offset)
            header = handle.read(30)
            if header[:4] != b"PK\x03\x04" or info.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
                raise ValueError(f"Modelpakket {self.path.name} is beschadigd of gewijzigd.")
            handle.seek(info.header_offset + 30 + int.from_bytes(header[26:28], "little")
                        + int.from_bytes(header[28:30], "little"))
            return info, handle.read(info.compress_size)

    def fingerprints(self) -> list[dict[str, Any]]:
        """Fingerprints of every training original (loaded on first use)."""

        if self._fingerprints is None:
            raw = b"[]"
            if self.path is not None:
                with zipfile.ZipFile(self.path) as archive:
                    if "fingerprints.json" in archive.namelist():
                        raw = archive.read("fingerprints.json")
            data = _loads_in_pieces(raw, depth=1)
            expected = self.manifest.get("fingerprints_sha256")
            if expected and _canonical_digest(data, depth=1) != expected:
                raise ValueError("Vingerafdrukken in het modelpakket zijn beschadigd.")
            self._fingerprints = data
        return self._fingerprints

    # dict-style access to the manifest keeps call sites simple
    def __getitem__(self, key: str) -> Any:
        return self.manifest[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.manifest.get(key, default)

    @property
    def package_id(self) -> str:
        return self.manifest["package_id"]

    def variants(self) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
        for family in self.manifest["families"]:
            for variant in family["variants"]:
                yield family, variant

    def load_variant(self, variant_id: str) -> dict[str, Any]:
        if variant_id in self._cache:
            self._cache[variant_id] = self._cache.pop(variant_id)  # most recently used last
            return self._cache[variant_id]
        if self._sha_of is None:
            self._sha_of = {variant["variant_id"]: variant["sha256"] for _family, variant in self.variants()}
        expected = self._sha_of[variant_id]
        raw = self._blobs.get(variant_id)
        if raw is None:
            if self.path is None:
                raise KeyError(variant_id)
            raw = self._read_member(f"variants/{variant_id}.json")
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError(f"Variantbestand {variant_id} in het modelpakket is beschadigd.")
        data = json.loads(raw)
        if self.path is not None:  # examples that failed on a car or in an audit are never used (see .audit)
            from .audit import rejected

            bad = rejected(Path(self.path).parent.parent)
            if bad:
                for profile, pairs in data.get("known_pairs", {}).items():
                    data["known_pairs"][profile] = [q for q in pairs if q.get("pair_id") not in bad
                                                    and q.get("tuned_sha256") not in bad]
        sizes = self.__dict__.setdefault("_cache_sizes", {})
        sizes[variant_id] = len(raw)
        while len(self._cache) >= VARIANTS_KEPT and (  # one choice goes back and forth between a few variants
                sum(sizes.get(key, 0) for key in self._cache) + len(raw) > VARIANT_BYTES_KEPT):
            sizes.pop(next(iter(self._cache)), None)
            self._cache.pop(next(iter(self._cache)))
        self._cache[variant_id] = data
        return data


def prepare_variant(pairs_by_profile: dict[str, list[TrainingPair]],
                    extra_known: dict[str, Iterable[TrainingPair]] | None = None,
                    zone_pairs: Iterable[TrainingPair] = (),
                    settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Learn every profile of one software variant into a cacheable unit.

    ``pairs_by_profile`` holds the learning pairs (already capped),
    ``extra_known`` pairs beyond the cap that stay available as exact known
    pairs, ``zone_pairs`` pairs of unrecognised versions used only to spot
    already-modified input.
    """

    cfg = dict(DEFAULT_SETTINGS)
    cfg.update(settings or {})
    extra_known = extra_known or {}
    learning = {k: sorted(v, key=lambda p: p.pair_id) for k, v in pairs_by_profile.items() if v}
    first = learning[min(learning)][0]
    variant_id = variant_id_for(first.family_key, first.variant_key)
    profiles: dict[str, Any] = {}
    known_pairs: dict[str, list[dict[str, Any]]] = {}
    all_known: list[TrainingPair] = []
    learn_ids: set[str] = set()
    for profile, learn_set in sorted(learning.items()):
        learn_set = learn_set[:MAX_LEARNING_PAIRS]
        learn_ids.update(p.pair_id for p in learn_set)
        profiles[profile] = learn_profile(learn_set, cfg)
        known = sorted({p.pair_id: p for p in [*learning[profile], *extra_known.get(profile, ())]}.values(),
                       key=lambda p: p.pair_id)
        all_known.extend(known)
        known_pairs[profile] = [
            {
                "pair_id": p.pair_id,
                "project_name": p.record.get("project_name", ""),
                "original_sha256": p.record.get("original_sha256"),
                "tuned_sha256": p.record.get("tuned_sha256"),
                "tuned_version_name": p.record.get("tuned_version_name", ""),
                "edits": known_pair_edits(p),
            }
            for p in known
        ]
    zones = []
    zone_sources = [p for profile in sorted(learning) for p in learning[profile][:MAX_LEARNING_PAIRS]]
    zone_sources += sorted(zone_pairs, key=lambda p: p.pair_id)[:MAX_LEARNING_PAIRS]
    for pair in zone_sources:
        for zone in learn_modification_zones([pair], cfg):
            zone["profile"] = pair.profile
            zones.append(zone)
    zones.sort(key=lambda z: (z["start"], z["end"], z["profile"], z["label"]))
    blob = {"variant_id": variant_id, "profiles": profiles, "known_pairs": known_pairs,
            "modification_zones": zones}
    raw = _canonical(blob).decode()
    projects = sorted({p.record.get("project_sha256", "") for p in all_known} - {""})
    states = sorted({p.record.get("checksum_state", "UNKNOWN") for p in all_known})
    entry = {
        "variant_id": variant_id,
        "variant_key": first.variant_key,
        "identity": first.identity,
        "size": len(first.original),
        "pairs": sorted(p.pair_id for p in all_known),
        "learning_pairs": sorted(learn_ids),
        "projects": projects,
        "read_forms": sorted({p.record.get("read_form", "onbekend") for p in all_known}),
        "evidence_level": "REPRODUCTION_ONLY" if len(projects) < 2 else "MULTI_PROJECT",
        "profiles": {k: v["statistics"] | {"known_pairs": len(known_pairs[k])} for k, v in profiles.items()},
        "sha256": hashlib.sha256(raw.encode()).hexdigest(),
    }
    selection = [
        {k: v for k, v in sorted(p.record.items())} | {
            "pair_id": p.pair_id, "profile": p.profile, "variant_id": variant_id,
            "used_for_learning": p.pair_id in learn_ids,
        }
        for p in all_known
    ]
    fingerprints = []
    seen: set[str] = set()
    for p in all_known:
        sha = p.record.get("original_sha256")
        if sha in seen:
            continue
        seen.add(sha)
        fingerprints.append({
            "variant_id": variant_id, "family_key": first.family_key, "original_sha256": sha, "size": len(p.original),
            "fp": base64.b64encode(fingerprint(p.original)).decode(),
            "anchors": base64.b64encode(anchors(p.original)).decode(),
            "vehicle": p.record.get("vehicle", ""), "project": p.record.get("project_name", ""),
            "ecu": p.record.get("ecu_type", "") or first.family_key.rsplit("|", 1)[0],
            "profiles": sorted({q.profile for q in all_known if q.record.get("original_sha256") == sha}),
        })
    family = {
        "family_key": first.family_key,
        "ecu_type": first.record.get("ecu_type") or first.family_key.rsplit("|", 1)[0],
        "ecu_manufacturer": first.record.get("ecu_manufacturer", ""),
        "size": len(first.original),
        "family_identity": {"ecu_type": first.identity.get("ecu_type", [])},
        "states": states,
    }
    return {"family": family, "entry": entry, "blob": raw, "selection": selection, "fingerprints": fingerprints}


class PackageBuilder:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings.update(settings or {})
        self.families: dict[str, dict[str, Any]] = {}
        self.blobs = _CompressedBlobs()
        self.selection: list[dict[str, Any]] = []
        self.fingerprints: list[dict[str, Any]] = []

    def add_prepared(self, unit: dict[str, Any]) -> None:
        info = unit["family"]
        family = self.families.setdefault(info["family_key"], {
            **{k: v for k, v in info.items() if k != "states"},
            "variants": [],
            "reference_checksum_states": [],
        })
        family["reference_checksum_states"] = sorted(set(family["reference_checksum_states"]) | set(info["states"]))
        family["variants"].append(unit["entry"])
        self.blobs[unit["entry"]["variant_id"]] = unit["blob"].encode()
        self.selection.extend(unit["selection"])
        self.fingerprints.extend(unit.get("fingerprints", []))

    def take_over(self, package: Package, family: dict[str, Any]) -> None:
        """A whole family in which nothing changed since ``package``. Its examples and fingerprints are added
        by the caller, in the order of a full run."""

        self.families[family["family_key"]] = {
            **{k: v for k, v in family.items() if k != "integrity"}, "variants": list(family["variants"]),
            "reference_checksum_states": list(family["integrity"]["reference_checksum_states"])}
        for entry in family["variants"]:
            self.blobs.take_over(package, entry["variant_id"])

    def add_variant(self, pairs_by_profile: dict[str, list[TrainingPair]],
                    extra_known: dict[str, Iterable[TrainingPair]] | None = None,
                    zone_pairs: Iterable[TrainingPair] = ()) -> dict[str, Any]:
        unit = prepare_variant(pairs_by_profile, extra_known, zone_pairs, self.settings)
        self.add_prepared(unit)
        return unit

    def finish(self, *, holdout: list[str] | None = None, excluded: list[dict[str, Any]] | None = None,
               test_results: dict[str, Any] | None = None) -> Package:
        families = []
        for key in sorted(self.families):
            family = self.families[key]
            family["variants"].sort(key=lambda v: v["variant_id"])
            states = family.pop("reference_checksum_states")
            family["integrity"] = {
                "reference_checksum_states": states,
                "contract": "UNKNOWN",
                "explanation": (
                    "Trainingsreferenties: " + ", ".join(states) + ". Een ECU-checksum- of "
                    "handtekeningmethode is niet geverifieerd; zonder bevestigd contract wordt "
                    "geen gebruiksklare BIN geschreven."
                ),
            }
            families.append(family)
        selection = sorted(self.selection, key=lambda r: r["pair_id"])
        manifest = {
            "format": PACKAGE_FORMAT,
            "schema_version": PACKAGE_SCHEMA,
            "software_version": SOFTWARE_VERSION,
            "settings": self.settings,
            "data_version": hashlib.sha256(_canonical([r["pair_id"] for r in selection])).hexdigest(),
            "training_selection": selection,
            "holdout_pairs": sorted(holdout or []),
            "excluded_candidates": sorted(excluded or [], key=_canonical),
            "families": families,
            "test_results": test_results or {},
        }
        manifest["fingerprints_sha256"] = hashlib.sha256(_canonical(self.fingerprints)).hexdigest()
        manifest["package_id"] = hashlib.sha256(_canonical(manifest)).hexdigest()[:16]
        manifest["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return Package(manifest, self.blobs, fingerprints=list(self.fingerprints))


def build_package(pairs: list[TrainingPair], *, other_pairs: list[TrainingPair] | None = None,
                  settings: dict[str, Any] | None = None, holdout: list[str] | None = None,
                  excluded: list[dict[str, Any]] | None = None,
                  test_results: dict[str, Any] | None = None) -> Package:
    """In-memory convenience wrapper (tests, small sets). Every recognised
    profile is learned; ``other_pairs`` (unrecognised versions) only feed the
    modification zones."""

    holdout_set = set(holdout or [])
    builder = PackageBuilder(settings)
    groups: dict[tuple[str, str], dict[str, list[TrainingPair]]] = {}
    zones: dict[tuple[str, str], list[TrainingPair]] = {}
    for pair in [*pairs, *(other_pairs or [])]:
        if pair.pair_id in holdout_set:
            continue
        key = (pair.family_key, pair.variant_key)
        if pair.profile in ("other", "original"):
            zones.setdefault(key, []).append(pair)
        else:
            groups.setdefault(key, {}).setdefault(pair.profile, []).append(pair)
    for key in sorted(groups):
        builder.add_variant(groups[key], zone_pairs=zones.get(key, []))
    return builder.finish(holdout=sorted(holdout_set), excluded=excluded, test_results=test_results)


def package_content_id(manifest: dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k not in ("package_id", "created_at")}
    return _canonical_digest(body, depth=2)[:16]


def write_package(package: Package, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pkg-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            _write_archive(package, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def _write_archive(package: Package, target: Any) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=_ZIP_LEVEL) as archive:
        info = zipfile.ZipInfo("manifest.json", _ZIP_DATE)
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, json.dumps(package.manifest, indent=1, sort_keys=True), compresslevel=_ZIP_LEVEL)
        written: set[str] = set()
        for _family, variant in package.variants():
            vid = variant["variant_id"]
            if vid in written:
                continue  # a variant listed under two families is stored once
            written.add(vid)
            packed = package._blobs.packed(vid) if isinstance(package._blobs, _CompressedBlobs) else None
            if packed is not None:
                _write_packed(archive, *packed)
                continue
            info = zipfile.ZipInfo(f"variants/{vid}.json", _ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, package._blobs.get(vid) or _read_blob(package, vid), compresslevel=_ZIP_LEVEL)
        info = zipfile.ZipInfo("fingerprints.json", _ZIP_DATE)
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, _canonical(package.fingerprints()), compresslevel=_ZIP_LEVEL)


def _write_packed(archive: zipfile.ZipFile, source: zipfile.ZipInfo, raw: bytes) -> None:
    """Add a member that is already packed (zipfile itself can only pack again)."""

    info = zipfile.ZipInfo(source.filename, _ZIP_DATE)
    info.compress_type = source.compress_type
    info.CRC, info.compress_size, info.file_size = source.CRC, len(raw), source.file_size
    handle = archive.fp
    handle.seek(archive.start_dir)
    info.header_offset = handle.tell()
    archive._writecheck(info)
    archive._didModify = True
    handle.write(info.FileHeader(zip64=False))
    handle.write(raw)
    archive.start_dir = handle.tell()
    archive.filelist.append(info)
    archive.NameToInfo[info.filename] = info


def _read_blob(package: Package, variant_id: str) -> bytes:
    with zipfile.ZipFile(package.path) as archive:
        return archive.read(f"variants/{variant_id}.json")


def read_package(path: Path) -> Package:
    try:
        with zipfile.ZipFile(path) as archive:
            manifest = _loads_in_pieces(archive.read("manifest.json"), depth=2)
            names = set(archive.namelist())
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError(f"Geen geldig modelpakket: {path.name} ({exc})") from exc
    if manifest.get("format") != PACKAGE_FORMAT or manifest.get("schema_version") != PACKAGE_SCHEMA:
        raise ValueError(f"Onbekend of verouderd pakketformaat in {path.name}; werk de bibliotheek opnieuw bij.")
    if package_content_id(manifest) != manifest.get("package_id"):
        raise ValueError(f"Modelpakket {path.name} is beschadigd of gewijzigd (ID klopt niet).")
    package = Package(manifest, path=path)
    for _family, variant in package.variants():
        if f"variants/{variant['variant_id']}.json" not in names:
            raise ValueError(f"Modelpakket {path.name} mist variant {variant['variant_id']}.")
    return package


class PackageStore:
    """Local package store with an active pointer and rollback history."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or default_store_root()
        self.packages_dir = self.root / "packages"
        self.state_path = self.root / "active.json"
        self.contracts_path = self.root / "integrity_contracts.json"

    def _state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"active": None, "history": []}
        state = read_json(self.state_path, None)
        return state if isinstance(state, dict) else {"active": None, "history": []}

    def _write_state(self, state: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        write_json(self.state_path, state, indent=2)

    KEEP_VERSIONS = 5

    def _summary_path(self, package_id: str) -> Path:
        return self.packages_dir / f"{package_id}.summary.json"

    def install(self, package: Package, activate: bool = True) -> Path:
        path = self.packages_dir / f"{package.package_id}{PACKAGE_SUFFIX}"
        if not path.exists():
            write_package(package, path)
        write_json(self._summary_path(package.package_id), {
            "package_id": package.package_id,
            "created_at": package["created_at"],
            "families": len(package["families"]),
            "variants": sum(1 for _ in package.variants()),
            "pairs": len(package["training_selection"]),
        })
        if activate:
            state = self._state()
            if state["active"] and state["active"] != package.package_id:
                state["history"].append(state["active"])
            state["active"] = package.package_id
            self._write_state(state)
            self.prune()
        return path

    def prune(self, keep: int | None = None) -> list[str]:
        """Keep the active version and the most recent previous ones; delete
        older versions (they can be large). Returns the removed ids."""

        keep = self.KEEP_VERSIONS if keep is None else keep
        state = self._state()
        history = [h for h in state["history"] if h != state["active"]]
        kept = set(history[-(keep - 1):] if keep > 1 else []) | {state["active"]}
        removed = []
        if self.packages_dir.exists():
            for path in self.packages_dir.glob(f"*{PACKAGE_SUFFIX}"):
                package_id = path.name[:-len(PACKAGE_SUFFIX)]
                if package_id not in kept:
                    try:
                        path.unlink()
                        self._summary_path(package_id).unlink(missing_ok=True)
                        removed.append(package_id)
                    except OSError:
                        pass  # in use by another process: removed next time
        if removed or len(state["history"]) != len(history):
            state["history"] = [h for h in history if h in kept]
            self._write_state(state)
        return removed

    def install_file(self, source: Path, activate: bool = True) -> Package:
        package = read_package(source)
        self.install(package, activate=activate)
        return package

    def active_id(self) -> str | None:
        return self._state()["active"]

    def load_active(self) -> Package | None:
        active = self.active_id()
        if not active:
            return None
        return read_package(self.packages_dir / f"{active}{PACKAGE_SUFFIX}")

    def list_packages(self) -> list[dict[str, Any]]:
        """Fast listing from the small summary files (no package is opened)."""

        items = []
        if self.packages_dir.exists():
            for path in sorted(self.packages_dir.glob(f"*{PACKAGE_SUFFIX}")):
                package_id = path.name[:-len(PACKAGE_SUFFIX)]
                summary = read_json(self._summary_path(package_id), None)
                if not isinstance(summary, dict):
                    try:
                        with zipfile.ZipFile(path) as archive:
                            manifest = json.loads(archive.read("manifest.json"))
                        summary = {"package_id": package_id, "created_at": manifest.get("created_at", ""),
                                   "families": len(manifest.get("families", [])),
                                   "variants": sum(len(f["variants"]) for f in manifest.get("families", [])),
                                   "pairs": len(manifest.get("training_selection", []))}
                        write_json(self._summary_path(package_id), summary)
                    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
                        items.append({"path": str(path), "error": str(exc)})
                        continue
                items.append(dict(summary, path=str(path)))
        return items

    def suspend(self, package_id: str) -> None:
        """Keep the former package in history when no valid training examples remain."""
        state = self._state()
        if state["active"] == package_id:
            state["history"].append(package_id)
            state["active"] = None
            self._write_state(state)

    def rollback(self) -> str:
        state = self._state()
        if not state["history"]:
            raise ValueError("Er is geen vorige pakketversie om naar terug te gaan.")
        previous = state["history"].pop()
        state["active"] = previous
        self._write_state(state)
        return previous

    def contracts(self) -> dict[str, Any]:
        if not self.contracts_path.exists():
            return {}
        data = read_json(self.contracts_path, {})
        if not isinstance(data, dict):
            return {}
        # Contracts recorded before family keys were normalized keep working.
        normalized: dict[str, Any] = {}
        for key, value in data.items():
            normalized.setdefault(normalize_family_key(key), value)
        return normalized

    def set_contract(self, family_key: str, contract: str, evidence: str) -> None:
        if contract not in ("FLASH_TOOL_CORRECTS_ON_WRITE", "UNKNOWN"):
            raise ValueError("Onbekend integriteitscontract.")
        if contract != "UNKNOWN" and len(evidence.strip()) < 10:
            raise ValueError("Leg vast waarop het contract berust (minimaal 10 tekens).")
        data = self.contracts()
        data[normalize_family_key(family_key)] = {
            "contract": contract,
            "evidence": evidence.strip(),
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        write_json(self.contracts_path, data, indent=2)
