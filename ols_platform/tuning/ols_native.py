"""Self-contained WinOLS project reader for the tuning library.

Reads only what training needs, so the app can analyse an archive without
WinOLS and without the GPL py-ols parser:

* header strings (make, model, ..., ecu_type, sw_number, hw_number, hw_code)
  stored as length-prefixed cp1252 strings from offset 0x18;
* the binary-version record (class marker 0x42007899) that gives the base
  offset, blob size and number of version slots;
* version images at ``base + 4 + i * blob_size`` (verified against 14
  independent WinOLS exports, see TUNING_STATUS.md);
* newer projects (format 859) have no such record: their version images
  follow the marker 0x98728833 back to back up to the end of the file, the
  original first (verified on five projects against the exported .bin files).
  The reader reports where that area starts; the caller divides it by the
  number of versions in the RevisionTag.

Format facts were cross-checked against py-ols' output on the repository
samples (tests/test_tuning_native.py); no parser code was copied.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = b"\x0b\x00\x00\x00WinOLS File\x00"
HEADER_FIELDS = (
    "make", "model", "engine", "year", "fuel_type", "displacement", "power",
    "gearbox", "memory_type", "ecu_manufacturer", "ecu_type", "sw_number",
    "hw_number", "hw_code", "user",
)
VERSION_MARKER = struct.pack("<I", 0x42007899)
IMAGE_SHIFT = 4
TERMINATED_STRINGS_BEFORE = 440  # older formats end every non-empty header string with a NUL
MIN_BLOB = 0x4000  # 16 KB: older ECUs keep their data in 32 KB memories
IMAGE_AREA_MARKER = struct.pack("<I", 0x98728833)
IMAGE_AREA_SEARCH = 64 * 1024 * 1024
MAX_AREA_CANDIDATES = 4


@dataclass
class NativeSlot:
    slot_index: int
    blob_offset: int
    blob_size: int
    raw_sha256: str = ""
    binary_status: str = "present"


@dataclass
class NativeSnapshot:
    format_version: int
    metadata: dict[str, str]
    version_slots: list[NativeSlot]
    maps: tuple = ()
    issues: list[str] = field(default_factory=list)
    # newer format: offsets of the marker before the back-to-back version images
    image_areas: list[int] = field(default_factory=list)


class NativeOlsReader:
    parser_name = "ols-tuner-native"
    parser_version = "1"

    def inspect(self, source: Path) -> NativeSnapshot:
        with source.open("rb") as handle:
            head = handle.read(0x4000)
            handle.seek(0, 2)
            size = handle.tell()
            snapshot = parse_header_and_layout(head, size)
            if not snapshot.version_slots:
                snapshot.image_areas = _find_image_areas(handle, size)
        return snapshot


def _find_image_areas(handle, size: int) -> list[int]:
    """Offsets of the image-area marker (newer projects), first ones only."""

    found: list[int] = []
    chunk, overlap, pos = 1 << 20, len(IMAGE_AREA_MARKER) - 1, 0
    handle.seek(0)
    tail = b""
    while pos < min(size, IMAGE_AREA_SEARCH) and len(found) < MAX_AREA_CANDIDATES:
        block = handle.read(chunk)
        if not block:
            break
        data = tail + block
        base = pos - len(tail)
        i = data.find(IMAGE_AREA_MARKER)
        while i >= 0 and len(found) < MAX_AREA_CANDIDATES:
            if base + i not in found:
                found.append(base + i)
            i = data.find(IMAGE_AREA_MARKER, i + 1)
        tail = data[-overlap:]
        pos += len(block)
    return found


def _string(data: bytes, pos: int) -> tuple[str | None, int]:
    if pos + 4 > len(data):
        return None, 0
    (length,) = struct.unpack_from("<I", data, pos)
    if length > 200:
        return None, 0
    raw = data[pos + 4:pos + 4 + length]
    if len(raw) != length:
        return None, 0
    return raw.decode("cp1252", errors="replace").rstrip("\x00").strip(), 4 + length


def parse_header_and_layout(head: bytes, file_size: int) -> NativeSnapshot:
    if not head.startswith(MAGIC):
        raise ValueError("Geen WinOLS-project (handtekening ontbreekt).")
    (format_version,) = struct.unpack_from("<H", head, 16)
    metadata: dict[str, str] = {}
    pos = 0x18
    for name in HEADER_FIELDS:
        value, consumed = _string(head, pos)
        if value is None:
            break
        metadata[name] = value
        pos += consumed
        if format_version < TERMINATED_STRINGS_BEFORE and consumed > 4:
            pos += 1
    issues: list[str] = []
    slots: list[NativeSlot] = []
    search = 0x100
    while True:
        marker = head.find(VERSION_MARKER, search, 0x2000)
        if marker < 0:
            issues.append("Geen binair versierecord gevonden.")
            break
        start = marker - 12
        search = marker + 4
        if start < 0:
            continue
        index, base, blob, _m, count = struct.unpack_from("<5I", head, start)
        if not (0 < count <= 20 and index < count and MIN_BLOB <= blob <= 0x10000000):
            continue
        if base + count * blob > file_size + 4:
            continue
        slots = [NativeSlot(i, base + i * blob, blob) for i in range(count)]
        break
    return NativeSnapshot(format_version, metadata, slots, (), issues)
