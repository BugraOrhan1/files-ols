"""Checksum check for Bosch ECUs whose checksums can be found without
knowing the software, and correction of the full ME7 checksum set.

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

``correct`` rewrites the full ME7 set (me7_checksums, measured against tunes
the WinOLS checksum module corrected). MED17/EDC17 areas are only checked: in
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

try:  # optional: with numpy the candidates are picked in one pass (0.42 s -> a few ms for a 4 MB file)
    import numpy as _np
except Exception:  # noqa: BLE001 - not installed or not loading on this PC: the loop below still works
    _np = None


def _inverse_pairs(image: bytes, shift: int, words) -> Any:
    """The indexes i where words[i + 2] is the inverse of words[i + 3], in order (all i without numpy)."""

    if _np is None or len(words) < 4:
        return range(len(words) - 3)
    seen = _np.frombuffer(image, dtype="<u4", offset=shift, count=len(words))
    return (_np.flatnonzero((seen[2:-1] ^ seen[3:]) == 0xFFFFFFFF)).tolist()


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
        for i in _inverse_pairs(image, shift, words):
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


# ----- correction (the full ME7 set) ----------------------------------------------

# Measured on the library's 8,309 ME7 pairs: of the tunes the WinOLS checksum
# module corrected and whose layout is recognised, 304 are reproduced byte for
# byte; in the 3 others the WinOLS file itself does not verify (the app's does).
# Files whose layout is not recognised (ME7.6.x, ME7.8, ME7.9.x, other sizes)
# are never written, only checked.
CORRECTION_ENABLED = True


def correct(original: bytes, output: bytes) -> tuple[bytes, dict[str, Any]]:
    """Recompute every ME7 checksum the tune broke (me7_checksums).

    Nothing is written unless the original verifies completely, the tune kept
    the checksum layout and everything verifies afterwards. MED17/EDC17 areas
    are never written: their main areas end in a signature block that only the
    flash tool can handle.

    Report: ``fields`` [(start, end)) written, ``fixed`` count, ``names``,
    ``me7`` (the file is a recognised ME7), ``refused`` (why nothing was done
    although the tune broke a checksum), ``remaining`` areas still wrong."""

    from . import me7_checksums as me7

    report: dict[str, Any] = {"fields": [], "fixed": 0, "names": [], "me7": False, "refused": "",
                              "remaining": [], "checked": 0}
    try:
        me7.layout(original)
        report["me7"] = True
    except me7.Unsupported:
        report["remaining"] = (compare(original, output) or {}).get("broken", [])
        return output, report
    fixed, result = me7.correct(original, output)
    if not result["ok"]:
        report["refused"] = result["reason"]
        report["remaining"] = (compare(original, output) or {}).get("broken", [])
        return output, report
    report.update(fields=result["fields"], fixed=result["fixed"], names=result["names"],
                  checked=result.get("checked", 0), rsa=result.get("rsa", False))
    report["remaining"] = (compare(original, fixed) or {}).get("broken", [])
    return fixed, report


def correction_note(report: dict[str, Any]) -> str:
    if report.get("fixed"):
        kinds = sorted(set(report["names"]))
        return (f"Checksum gecorrigeerd door de app (volledige ME7-set): {report['fixed']} checksumvelden opnieuw "
                f"berekend ({', '.join(kinds)}). Daarna kloppen alle {report['checked']} ME7-checksums"
                + (" en de RSA-handtekening" if report.get("rsa") else "") + ". Laat AutoTuner bij het schrijven "
                "de checksum toch nog controleren.")
    if report.get("refused"):
        return (f"Checksum NIET gecorrigeerd door de app: {report['refused']}. Laat de checksum corrigeren "
                "(WinOLS-checksummodule of AutoTuner) en controleer het bestand opnieuw voor het schrijven.")
    return ""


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
