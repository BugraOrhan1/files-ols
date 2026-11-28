"""Checksum check (no correction) for ECUs with multipoint checksums.

Bosch ME7.x and related ECUs store a table of 16-byte records: start
address, end address, the sum of all 16-bit little-endian words in that
range, and the bitwise inverse of that sum. The inverse makes a record
recognisable on its own (a random match is 1 in 2**32), so the table is
found without knowing the software.

Measured on the library (28-11-2026): on 20 ME7.5 originals 1176 of 1178
records verify; on their tunes only 1106, because tuners mostly store tunes
without checksum correction (WinOLS: 65% "not corrected", 3% "corrected").

This only *checks*. ME7 has more checksums than this table, so a file whose
multipoint sums are right is not proven correct, and nothing is corrected.
"""

from __future__ import annotations

from array import array
from typing import Any

BASES = (0x800000, 0x0, 0x80000, 0x400000, 0xA00000)
MAX_SIZE = 4 * 1024 * 1024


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


def check(image: bytes) -> dict[str, Any] | None:
    """None when the image has no multipoint table (at least two records)."""

    records = multipoint_records(image)
    if len(records) < 2:
        return None
    bad = [(at, start, end) for at, start, end, stored in records if word_sum(image, start, end) != stored]
    return {"kind": "MULTIPOINT", "records": len(records), "valid": len(records) - len(bad), "bad": bad}


def compare(original: bytes, output: bytes) -> dict[str, Any] | None:
    """What the tune did to the checksums the original had right; None
    when the original has no table or its table does not verify (then this
    check cannot tell anything)."""

    before = check(original)
    if before is None or before["valid"] < 0.95 * before["records"]:
        return None
    after = check(output)
    if after is None:
        return None
    broken = [b for b in after["bad"] if b not in before["bad"]]
    return {"kind": "MULTIPOINT", "records": before["records"], "broken": broken}


def note(original: bytes, output: bytes) -> str:
    result = compare(original, output)
    if result is None:
        return ""
    if not result["broken"]:
        return (f"Checksumcontrole (multipoint, {result['records']} blokken): na de tune kloppen ze nog. Dat zijn "
                "niet alle checksums van deze ECU; de flasher moet de rest controleren.")
    where = ", ".join(f"0x{start:X}-0x{end:X}" for _at, start, end in result["broken"][:4])
    return (f"Checksumcontrole: {len(result['broken'])} van {result['records']} multipoint-checksumblokken kloppen "
            f"niet meer na de tune (bijv. {where}). De app corrigeert dit niet: laat AutoTuner of WinOLS de checksum "
            "corrigeren voor het schrijven.")
