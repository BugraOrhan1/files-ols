"""Checksum check for Bosch ECUs whose checksums can be found without
knowing the software, and correction of the ME7 multipoint sums.

Why: a tuned file is written by the flash tool. AutoTuner's own help says
that modified data from a bench/boot backup must have its checksum corrected
before writing ("the user must systematically correct the checksum"), and no
list says for which ECUs AutoTuner does it by itself. A wrong checksum can
make the ECU refuse to start. So the app checks what it can and says which
checksum areas the tune breaks; it never claims the file is safe.

Two kinds are recognised:

``MULTIPOINT`` (ME7.x and related): a table of 16-byte records - start
address, end address, the sum of the 16-bit little-endian words in that
range, and the inverse of that sum. Measured: on 20 ME7.5 originals 1176 of
1178 records verify.

``MEDC17`` (MED17/EDC17/ME17, TriCore): blocks with a header that holds up
to 8 checksum structures (start, end, seed 0xFADECAFE, expected 0xCAFEAFFE,
algorithm). The area is made to hit the expected value by an adjust word,
so it verifies on its own: CRC32 (reflected, poly 0xEDB88320, no final xor;
result is the complement of the expected value) or ADD32 (sum of
little-endian dwords). Layout as documented by the MIT-licensed
medc17-checksum-tool (C. Howell). Measured: 14 of 14 areas on EDC17C46
originals verify.

``correct`` rewrites only the multipoint sums (measured against tunes the
WinOLS checksum module corrected). MED17/EDC17 areas are only checked: in
real files the main areas end in a 140-byte block that changes with the data
of other blocks too (a signature), which only the flash tool can handle.

Only areas that are right in the original are judged, and an
ECU can have more checks than these (e.g. signatures), so a file whose
areas verify is not proven safe; the report says so.
"""

from __future__ import annotations

import struct
import zlib
from array import array
from typing import Any

BASES = (0x800000, 0x0, 0x80000, 0x400000, 0xA00000)
MAX_SIZE = 4 * 1024 * 1024
MEDC17_MAGIC = struct.pack("<II", 0xFADECAFE, 0xCAFEAFFE)
MEDC17_MAX_SIZE = 16 * 1024 * 1024
KIND_LABELS = {"MULTIPOINT": "multipoint (ME7)", "MEDC17": "MED17/EDC17-blok"}


# ----- ME7 multipoint ---------------------------------------------------------

def multipoint_records(image: bytes) -> list[tuple[int, int, int, int]]:
    """(offset, start, end, stored sum) of every record in the image."""

    size = len(image)
    if size > MAX_SIZE or size < 64:
        return []
    found = []
    for shift in (0, 2):
        usable = (size - shift) // 4 * 4
        words = array("I")
        words.frombytes(image[shift:shift + usable])
        if words.itemsize != 4:
            return []
        if array("I", [1]).tobytes()[0] != 1:  # big-endian host
            words.byteswap()
        for i in range(len(words) - 3):
            stored, inverse = words[i + 2], words[i + 3]
            if stored ^ inverse != 0xFFFFFFFF:
                continue
            start, end = words[i], words[i + 1]
            if not start < end or end - start < 0x100:
                continue
            for base in BASES:
                if base <= start and end - base < size and (start - base) % 2 == 0:
                    found.append((shift + 4 * i, start - base, end - base, stored))
                    break
    return sorted(found)


def word_sum(image: bytes, start: int, end: int) -> int:
    words = array("H")
    words.frombytes(image[start:end + 1 - ((end + 1 - start) % 2)])
    if array("H", [1]).tobytes()[0] != 1:
        words.byteswap()
    return sum(words) & 0xFFFFFFFF


def _multipoint_areas(image: bytes) -> list[dict[str, Any]]:
    return [{"kind": "MULTIPOINT", "at": at, "start": start, "end": end,
             "ok": word_sum(image, start, end) == stored}
            for at, start, end, stored in multipoint_records(image)]


# ----- MED17 / EDC17 -----------------------------------------------------------

def _canon(address: int) -> int:
    return (address & 0x0FFFFFFF) | 0x80000000


def crc32_raw(data: bytes, register: int) -> int:
    """Reflected CRC-32 (0xEDB88320) from ``register``, no final xor."""

    return (~zlib.crc32(data, (~register) & 0xFFFFFFFF)) & 0xFFFFFFFF


def add32(data: bytes, seed: int) -> int:
    words = array("I")
    words.frombytes(data[:len(data) // 4 * 4])
    if array("I", [1]).tobytes()[0] != 1:
        words.byteswap()
    return (seed + sum(words)) & 0xFFFFFFFF


def medc17_blocks(image: bytes) -> list[int]:
    """File offsets of MED17/EDC17 block headers."""

    if len(image) > MEDC17_MAX_SIZE:
        return []
    out = []
    at = image.find(MEDC17_MAGIC)
    while at >= 0:
        head = at - 64
        if head >= 0 and image[head + 0x0F] in (0x80, 0xA0):
            size = struct.unpack_from("<I", image, head + 4)[0]
            if 0x40 <= size and head + size <= len(image) \
                    and struct.unpack_from("<I", image, head + size - 4)[0] == 0xDEADBEEF:
                out.append(head)
        at = image.find(MEDC17_MAGIC, at + 1)
    return out


def _medc17_areas(image: bytes) -> list[dict[str, Any]]:
    areas = []
    for head in medc17_blocks(image):
        count = struct.unpack_from("<I", image, head + 0x2C)[0]
        if not 1 <= count <= 8:
            continue
        first = struct.unpack_from("<I", image, head + 0x34 + 4)[0]
        for k in range(count):
            at = head + 0x34 + 32 * k
            start, end, seed, expected, _ref, _addr, algorithm = struct.unpack_from("<7I", image, at + 4)
            begin = _canon(start) - _canon(first) + head
            stop = _canon(end) - _canon(first) + head + 1
            algorithm &= 0xFF
            if not 0 <= begin < stop <= len(image) or (stop - begin) % 4 or algorithm not in (0x00, 0x01):
                continue  # another layout or algorithm: not judged
            region = image[begin:stop]
            ok = (crc32_raw(region, seed) == (~expected & 0xFFFFFFFF)) if algorithm == 0x00 \
                else add32(region, seed) == expected
            areas.append({"kind": "MEDC17", "at": at, "start": begin, "end": stop - 1, "ok": ok,
                          "algorithm": "CRC32" if algorithm == 0 else "ADD32"})
    return areas


# ----- results -----------------------------------------------------------------

def areas(image: bytes) -> list[dict[str, Any]]:
    """Every recognised checksum area and whether it is right."""

    return _multipoint_areas(image) + _medc17_areas(image)


def check(image: bytes) -> dict[str, Any] | None:
    """ME7 multipoint table only (kept for callers that want just that)."""

    found = _multipoint_areas(image)
    if len(found) < 2:
        return None
    bad = [(a["at"], a["start"], a["end"]) for a in found if not a["ok"]]
    return {"kind": "MULTIPOINT", "records": len(found), "valid": len(found) - len(bad), "bad": bad}


def compare(original: bytes, output: bytes) -> dict[str, Any] | None:
    """Areas that are right in the original and wrong after the tune.

    None when the original has fewer than two verifying areas: then nothing
    can be said (unknown ECU, or a table that does not verify, e.g. another
    algorithm). Random matches of the structures do not verify."""

    before = [a for a in areas(original) if a["ok"]]
    if len(before) < 2:
        return None
    after = {(a["kind"], a["at"], a["start"], a["end"]): a["ok"] for a in areas(output)}
    broken = [a for a in before if not after.get((a["kind"], a["at"], a["start"], a["end"]), False)]
    kinds = sorted({a["kind"] for a in before})
    return {"kinds": kinds, "records": len(before), "broken": broken}


def verify(image: bytes) -> dict[str, Any]:
    """For a file about to be written (e.g. after WinOLS corrected it):
    how many recognised areas are right."""

    found = areas(image)
    good = [a for a in found if a["ok"]]
    return {"areas": len(found), "ok": len(good), "bad": [a for a in found if not a["ok"]],
            "kinds": sorted({a["kind"] for a in found})}


def verify_text(image: bytes) -> tuple[str, str]:
    """(kind, text) for the app: 'ok', 'warn' or 'error'."""

    result = verify(image)
    if result["areas"] < 2:
        return ("warn", "Voor dit bestand kent de app geen checksumindeling (alleen ME7 en MED17/EDC17 worden "
                        "herkend). Laat WinOLS of AutoTuner de checksum controleren en corrigeren.")
    kinds = ", ".join(KIND_LABELS.get(k, k) for k in result["kinds"])
    if not result["bad"]:
        return ("ok", f"Alle {result['areas']} herkende checksumgebieden kloppen ({kinds}). Andere controles van de "
                      "ECU (zoals een handtekening) kan de app niet zien.")
    where = ", ".join(f"0x{a['start']:X}-0x{a['end']:X}" for a in result["bad"][:4])
    return ("error", f"{len(result['bad'])} van {result['areas']} herkende checksumgebieden kloppen NIET ({kinds}; "
                     f"bijv. {where}). Niet zo schrijven: corrigeer eerst de checksum (WinOLS-checksummodule of "
                     "AutoTuner) en controleer opnieuw.")


# ----- correction (ME7 multipoint only) -----------------------------------------

MAX_PASSES = 8
# Off until the whole ME7 set (main CRCs, byte sum, main program sum, background
# sums) is corrected too: measured on 295 WinOLS-corrected ME7 tunes, the
# multipoint sums are reproduced in 287, but nearly all also needed the others.
CORRECTION_ENABLED = False


def correct(original: bytes, output: bytes) -> tuple[bytes, dict[str, Any]]:
    """Recompute the ME7 multipoint sums that the tune broke.

    Only records that verify in the original and whose start/end words the
    tune left alone are rewritten (sum and inverse, 8 bytes each). A record
    can lie inside another record's range, so this repeats until nothing
    changes. MED17/EDC17 areas are never written: their main areas end in a
    signature block that only the flash tool can handle.

    Returns the image and a report: ``fields`` [(start, end)) of the bytes
    written, ``fixed`` records, ``remaining`` areas still wrong afterwards."""

    report: dict[str, Any] = {"fields": [], "fixed": 0, "remaining": [], "records": 0}
    records = [r for r in multipoint_records(original) if word_sum(original, r[1], r[2]) == r[3]]
    if len(records) < 2 or len(original) != len(output):
        report["remaining"] = (compare(original, output) or {}).get("broken", [])
        return output, report
    image = bytearray(output)
    usable = [r for r in records if image[r[0]:r[0] + 8] == original[r[0]:r[0] + 8]]
    report["records"] = len(records)
    touched = set()
    for _ in range(MAX_PASSES):
        changed = False
        for at, start, end, _stored in usable:
            total = word_sum(image, start, end)
            new = struct.pack("<II", total, total ^ 0xFFFFFFFF)
            if image[at + 8:at + 16] != new:
                image[at + 8:at + 16] = new
                touched.add(at)
                changed = True
        if not changed:
            break
    out = bytes(image)
    fields = [(at + 8, at + 16) for at in sorted(touched) if out[at + 8:at + 16] != original[at + 8:at + 16]]
    report["fields"] = fields
    report["fixed"] = len(fields)
    report["remaining"] = (compare(original, out) or {}).get("broken", [])
    return out, report


def correction_note(report: dict[str, Any]) -> str:
    if not report.get("fixed"):
        return ""
    text = (f"Checksum gecorrigeerd door de app: {report['fixed']} ME7-multipointchecksums opnieuw berekend "
            f"(van {report['records']}). ")
    if report["remaining"]:
        where = ", ".join(f"0x{a['start']:X}-0x{a['end']:X}" for a in report["remaining"][:4])
        return text + (f"Daarna kloppen er nog {len(report['remaining'])} gebieden niet (bijv. {where}): laat "
                       "AutoTuner of WinOLS de checksum corrigeren.")
    return text + ("Alle herkende checksumgebieden kloppen nu. ME7 heeft ook checksums die de app niet kent; laat "
                   "AutoTuner bij het schrijven de checksum controleren en corrigeren.")


def note(original: bytes, output: bytes) -> str:
    result = compare(original, output)
    if result is None:
        return ""
    kinds = ", ".join(KIND_LABELS.get(k, k) for k in result["kinds"])
    if not result["broken"]:
        return (f"Checksumcontrole ({kinds}, {result['records']} gebieden): na de tune kloppen ze nog. Dat zijn "
                "niet alle controles van deze ECU; de flasher moet de rest controleren.")
    where = ", ".join(f"0x{a['start']:X}-0x{a['end']:X}" for a in result["broken"][:4])
    return (f"Checksumcontrole: {len(result['broken'])} van {result['records']} checksumgebieden ({kinds}) kloppen "
            f"niet meer na de tune (bijv. {where}). De app corrigeert dit niet: laat de checksum corrigeren "
            "(WinOLS-checksummodule of AutoTuner) en controleer het bestand opnieuw met 'Checksum controleren…' "
            "voor het schrijven.")
