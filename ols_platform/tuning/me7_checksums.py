"""The full Bosch ME7.x checksum set: find, check and correct.

Ported from ME7Sum by 360trev and nyet (github.com/nyetwurk/ME7Sum, MIT
license: "Permission is hereby granted, free of charge, ... The above
copyright notice and this permission notice shall be included in all copies
or substantial portions of the Software."). The order and the code patterns
follow ME7Sum's main():

1. ROMSYS at 0x8000: startup sum, parameter page sum (program pages later)
2. CRC table: only checked; the tune must leave it alone
3. RSA signature: only VERIFIED. A tune that breaks it is refused; nothing
   is ever re-signed (ME7Sum's RSASign would replace the key)
4. main data CRCs (zlib CRC-32, chained) and the main byte sum
5. ROMSYS program pages (first and last word of every 8 KB page)
6. background checksums
7. main program checksum (16-bit word sum over two ranges, v/~v)
8. the two multipoint tables
9. everything again until nothing changes (a checksum can lie in another
   one's data)

Only the stored values are rewritten. ``correct`` refuses unless the
original verifies completely and the tune left the layout the same; after
correcting everything must verify again.

Measured on the library (WinOLS-corrected tunes, the tune's checksum fields
put back to the original's values, then corrected by this module): 304 of
307 byte-exact with WinOLS (ME7.1 55, ME7.1.1 79, ME7.5 164, ME7.5.10 5,
ME7 1); in the other 3 the WinOLS file itself does not verify. Refused, as
intended: 9 tunes that change the RSA-signed part, 9 originals that do not
verify themselves. Of 600 random non-ME7 512 KB/1 MB files, 7 were
recognised, all real ME7 images that verify completely.
"""

from __future__ import annotations

import hashlib
import re
import struct
import zlib
from array import array
from typing import Any

BASE = 0x800000
K512 = 512 * 1024
M1 = 1024 * 1024
DESC_LEN = 16
MAX_MP = 66
MAX_CRC_BLKS = 4
MAX_PASSES = 8
RSA_BLOCK = 128
BOOTROM_WHITELIST = ((0x0FA0F5CF, 0x0F4716B3), (0x0E59D5C8, 0x1077FB35))
def _crc_table() -> bytes:
    out = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        out.append(struct.pack("<I", c))
    return b"".join(out)


CRC_TABLE = _crc_table()


class Unsupported(Exception):
    """The file does not look like a complete, understood ME7 image."""


# ----- small helpers -----------------------------------------------------------

def _u16(img, off: int) -> int:
    return img[off] | (img[off + 1] << 8)


def _u32(img, off: int) -> int:
    return struct.unpack_from("<I", img, off)[0]


def _sum16(img, start: int, end: int) -> int:
    """ME7Sum CalcChecksumBlk16: words start/2 .. end/2 inclusive."""

    a, b = start // 2 * 2, end // 2 * 2 + 2
    words = array("H")
    words.frombytes(bytes(img[a:b]))
    if array("H", [1]).tobytes()[0] != 1:
        words.byteswap()
    return sum(words) & 0xFFFFFFFF


def _sum8(img, start: int, end: int) -> int:
    return sum(img[start:end + 1]) & 0xFFFFFFFF


def _pattern(needle: bytes, mask: bytes | None) -> re.Pattern:
    parts = []
    for i, n in enumerate(needle):
        m = 0xFF if mask is None else mask[i]
        if m == 0xFF:
            parts.append(re.escape(bytes([n])))
        elif m == 0:
            parts.append(b".")
        else:
            parts.append(b"[" + b"".join(b"\\x%02x" % b for b in range(256) if b & m == n & m) + b"]")
    return re.compile(b"(?s)(?=" + b"".join(parts) + b")")


_CACHE: dict[tuple, re.Pattern] = {}


def _search(img, length: int, needle: bytes, mask: bytes | None = None, start: int = 0) -> list[int]:
    """Even offsets i >= start with i + len(needle) < length that match."""

    key = (needle, mask)
    if key not in _CACHE:
        _CACHE[key] = _pattern(needle, mask)
    view = bytes(img[:length])
    n = len(needle)
    return [m.start() for m in _CACHE[key].finditer(view, start)
            if m.start() % 2 == 0 and m.start() + n < length]


def _find_data(img, length: int, needle: bytes, mask: bytes, off_l: int, off_h: int,
               limit: int) -> tuple[int, list[int], int | None]:
    """ME7Sum FindData: (found, first ``limit`` file offsets, match position if single)."""

    found, offsets, last = 0, [], None
    for i in _search(img, length, needle, mask):
        low = _u16(img, i + 2 * off_l)
        high = _u16(img, i + 2 * off_h)
        shift = 14 if high & 0xFE00 else 16
        addr = (high << shift) | low
        if BASE < addr and addr - BASE < length:
            if found < limit:
                offsets.append(addr - BASE)
                last = i
            found += 1
    return found, offsets, (last if found == 1 else None)


def _norm(length: int, start: int, end: int) -> tuple[int, int] | None:
    if start == 0xFFFFFFFF and end == 0xFFFFFFFF:
        return (start, end)
    if start < BASE or end < BASE:
        return None
    start, end = start - BASE, end - BASE
    if start > end or start >= length or end >= length:
        return None
    return (start, end)


def _b(*values: int) -> bytes:
    return bytes(values)


# ----- layout ------------------------------------------------------------------

def _work_length(img: bytes) -> tuple[int, str]:
    if len(img) == K512:
        return K512, "none"
    if len(img) == M1:
        if img[:K512] == img[K512:]:
            return K512, "doubled"
        if img[K512:] == b"\xff" * K512:
            return K512, "ff"
        return M1, "none"
    raise Unsupported("geen 512 KB of 1 MB ME7-bestand")


def _find_crc_tables(img, length: int) -> list[int]:
    n0 = _b(0xe6, 0xf4, 0, 0, 0xe6, 0xf5, 0x80, 0, 0xa9, 0x60, 0xc0, 0x62, 0x5c, 0x22)
    m0 = _b(0xff, 0xff, 0x01, 0, 0xff, 0xff, 0xfc, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff)
    n1 = _b(0xe6, 0xf4, 0, 0, 0xe6, 0xf5, 0x80, 0, 0xc0, 0xc2, 0x5c, 0x22)
    m1 = _b(0xff, 0xff, 0x01, 0, 0xff, 0xff, 0xfc, 0xff, 0xff, 0xff, 0xff, 0xff)
    found, off, _ = _find_data(img, length, n0, m0, 1, 3, 2)
    if found < 1 or found > 2:
        found, off, _ = _find_data(img, length, n1, m1, 1, 3, 2)
    keep = [o for o in off[:found] if 1 <= found <= 2 and o + 4 <= length and _u32(img, o) == 0][:2]
    if keep:
        return keep
    hits = _search(img, length, CRC_TABLE[:16])
    if 1 <= len(hits) <= 2:
        return [o for o in hits if _u32(img, o) == 0][:2]
    return []


def _find_rsa(img, length: int) -> dict[str, Any] | None:
    mask = _b(0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0, 0, 0xff, 0xff, 0xf0, 0xff, 0xff, 0xff)
    n0 = _b(0x80, 0x00, 0x88, 0x40, 0xE6, 0xF4, 0, 0, 0xE6, 0xF5, 0x80, 0, 0x88, 0x50)
    n1 = _b(0xE0, 0x44, 0x88, 0x40, 0xE6, 0xF4, 0, 0, 0xE6, 0xF5, 0x80, 0, 0x88, 0x50)
    f0, o0, _ = _find_data(img, length, n0, mask, 3, 5, 2)
    f1, o1, _ = _find_data(img, length, n1, mask, 3, 5, 2)
    if f0 != 2 or f1 != 1:
        return None
    s, n, e = o0[0], o0[1], o1[0]
    if s + RSA_BLOCK >= length or n + RSA_BLOCK >= length or e + 4 + RSA_BLOCK >= length:
        return None
    if struct.unpack_from(">I", img, e)[0] != 3:
        return None
    needle = _b(0xE1, 0x08, 0xF7, 0xF8, 0x00, 0xF0, 0xF2, 0xF4, 0, 0, 0xF2, 0xF5, 0, 0, 0xF6, 0xF4)
    nmask = _b(0xff, 0xcf, 0, 0, 0, 0xf0, 0xff, 0xff, 0, 0, 0xff, 0xff, 0, 0, 0, 0xff)
    hits = [i for i in _search(img, length, needle, nmask) if i + len(needle) + 2 < length]
    if len(hits) != 1:
        raise Unsupported("RSA gevonden maar MD5-gebieden niet")
    at = hits[0]
    count = ((img[at + 1] & 0xF0) >> 4) + 1
    table = _u16(img, at + 8) | 0x10000
    ranges = []
    if 0 < count <= 4:
        values = struct.unpack_from("<8I", img, table)
        for i in range(count):
            r = _norm(length, values[i], values[i + 4])
            if r is None:
                raise Unsupported("ongeldig MD5-gebied")
            ranges.append(r)
    if not ranges:
        raise Unsupported("geen MD5-gebieden")
    return {"s": s, "n": n, "e": e, "md5": ranges}


def _find_main_crcs(img, length: int) -> dict[str, Any]:
    crc = [[0, 0, 0] for _ in range(MAX_CRC_BLKS + 1)]  # start, end, offset
    pre_n = _b(0xE6, 0xFC, 0, 0, 0xE6, 0xFD, 0x80, 0, 0xE0, 0x0E, 0xDA, 0, 0, 0, 0xF6, 0xF4)
    pre_m = _b(0xff, 0xff, 0, 0, 0xff, 0xff, 0xf0, 0xff, 0xff, 0x0f, 0xff, 0, 0, 0, 0xff, 0xff)
    found, off, where = _find_data(img, length, pre_n, pre_m, 1, 3, 1)
    if found == 1:
        crc[0][0] = off[0]
        crc[0][1] = off[0] + (img[where + 9] >> 4) - 1
    n0 = _b(0xE6, 0xF8, 0, 0, 0xE6, 0xF9, 0x80, 0, 0xF2, 0xF4)
    m0 = _b(0xff, 0xff, 0, 0, 0xff, 0xff, 0xf0, 0xff, 0xff, 0xff)
    n1 = _b(0x10, 0x9B, 0xE6, 0xF4, 0, 0, 0xE6, 0xF5, 0x80, 0, 0x26, 0xF4, 0xF0, 0)
    m1 = _b(0xff, 0xff, 0xff, 0xff, 0, 0, 0xff, 0xff, 0xf0, 0xff, 0xff, 0xff, 0, 0xff)
    ret0 = ret1 = True
    found, off, _ = _find_data(img, length, n0, m0, 1, 3, MAX_CRC_BLKS)
    if 0 < found <= MAX_CRC_BLKS:
        for i, o in enumerate(off):
            crc[i + 1][0] = o
        ret0 = False
    found, off, _ = _find_data(img, length, n1, m1, 2, 4, MAX_CRC_BLKS)
    if 0 < found <= MAX_CRC_BLKS:
        for i, o in enumerate(off):
            crc[i + 1][1] = o
        ret1 = False
    if ret0 and ret1:
        blocks = _find_indirect_crc_blocks(img, length)
        if blocks:
            for i, (s, e) in enumerate(blocks):
                crc[i + 1][0], crc[i + 1][1] = s, e
    on = _b(0xF6, 0xF5, 0, 0, 0xE6, 0xF4, 0, 0, 0xE6, 0xF5, 0x80, 0, 0xDA, 0)
    om = _b(0xff, 0xff, 0, 0, 0xff, 0xff, 0x01, 0, 0xff, 0xff, 0xf0, 0xff, 0xff, 0xff)
    found, off, _ = _find_data(img, length, on, om, 3, 5, MAX_CRC_BLKS)
    if found == 3:
        for i, o in enumerate(off):
            crc[i + 1][2] = o
        if crc[4][0] and crc[4][1]:
            crc[4][2], crc[3][2] = crc[3][2], 0
    csm = 0
    c0 = _b(0xE1, 0x0C, 0xE6, 0xF4, 0, 0, 0xE6, 0xF5, 0x80, 0, 0xDA, 0)
    c1 = _b(0x04, 0x00, 0xE6, 0xF4, 0, 0, 0xE6, 0xF5, 0x80, 0, 0xDA, 0)
    cm = _b(0xff, 0xff, 0xff, 0xff, 0x01, 0, 0xff, 0xff, 0xf0, 0xff, 0xff, 0xff)
    found, off, _ = _find_data(img, length, c0, cm, 2, 4, 1)
    if found == 1:
        csm = off[0]
    elif found < 1:
        found, off, _ = _find_data(img, length, c1, cm, 2, 4, 1)
        if found == 1:
            csm = off[0]
    if not (crc[1][0] and crc[1][1] and (crc[1][2] or csm)):
        raise Unsupported("hoofd-CRC's niet gevonden")
    return {"crc": [tuple(c) for c in crc], "csm": csm}


def _find_indirect_crc_blocks(img, length: int) -> list[tuple[int, int]]:
    n = _b(0x16, 0xF9, 0, 0, 0x46, 0xF9, 0, 0, 0x3D, 0x02, 0x46, 0xF8, 0, 0, 0x9D, 0x05, 0xE6, 0xF4, 0, 0,
           0xC4, 0x40, 0x02, 0x00, 0x0D, 0x0A, 0xE7, 0xF8, 0, 0, 0xF7, 0xF8, 0x00, 0xF9, 0xF0, 0x48,
           0xE6, 0xF5, 0, 0)
    m = _b(0xff, 0xff, 0, 0, 0xff, 0xff, 0, 0, 0xff, 0xff, 0xff, 0xff, 0, 0, 0xff, 0xff, 0xff, 0xff, 0, 0,
           0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0, 0, 0xff, 0xff, 0, 0xff, 0xff, 0xff,
           0xff, 0xff, 0, 0)
    out = []
    count = 0
    for i in _search(img, length, n, m):
        if i >= 4 and img[i - 4] == 0x06 and img[i - 3] == 0xF8:
            start_lo = _u16(img, i - 2)
        elif i >= 2 and img[i - 2] == 0x08 and img[i - 1] == 0x80:
            start_lo = 0
        else:
            continue
        seg, seg2 = _u16(img, i + 2), _u16(img, i + 6)
        cmpv, gap, end_lo = _u16(img, i + 12), _u16(img, i + 18), _u16(img, i + 38)
        if seg != seg2 or end_lo <= start_lo or ((end_lo - gap - 1) & 0xFFFF) != cmpv:
            continue
        abs_s, abs_e = (seg << 16) | start_lo, (seg << 16) | end_lo
        if abs_s < BASE or abs_e <= BASE:
            continue
        fs, fe = abs_s - BASE, abs_e - 1 - BASE
        if fs >= length or fe >= length or fs > fe:
            continue
        if count < MAX_CRC_BLKS:
            out.append((fs, fe))
        count += 1
    return out if 1 <= count <= MAX_CRC_BLKS else []


def _find_bg(img, length: int) -> list[int]:
    lim = min(length, 0x20000)
    anchor = 0
    for i in range(0x10000, lim - DESC_LEN + 1, 2):
        s, e = struct.unpack_from("<II", img, i)
        if s == BASE + 0x14000 and e == BASE + i + 15:
            if anchor:
                return []
            anchor = i
    if not anchor:
        return []
    stack = [anchor]
    d = anchor
    while len(stack) < 4 and d >= 0x10000 + 16:
        prev = d - 16
        s, e, v, iv = struct.unpack_from("<4I", img, prev)
        size = e - s + 1
        if v ^ iv != 0xFFFFFFFF or s < BASE or e < BASE or s >= BASE + length or e >= BASE + length \
                or s >= e or size & 1 or size > 64 * 1024:
            break
        stack.append(prev)
        d = prev
    return stack[::-1]


def _find_mp(img, length: int, which: int, bg: list[int]) -> int:
    if which == 0:
        needle = struct.pack("<I", BASE + 0x24000)
        end_skip = BASE + 0x27FFF
    else:
        needle = struct.pack("<II", 0, 0x3FFF)
    found, offset = 0, 0
    for i in _search(img, length, needle, None, 0x10000):
        if i + DESC_LEN >= length:
            continue
        s, e, v, iv = struct.unpack_from("<4I", img, i)
        if which == 0 or v ^ iv == 0xFFFFFFFF:
            if which == 0 and i in bg:
                continue
            if which or e != end_skip:
                offset = i
                found += 1
    if found == 1:
        if which == 0:
            return offset
        v, iv = struct.unpack_from("<II", img, offset + DESC_LEN + 8)
        if v ^ iv == 0xFFFFFFFF:
            return offset
    return 0


def _bootrom(img, at: int) -> str:
    """'none', 'whitelisted', 'check' (in bootrom, compute), or raises."""

    d = [struct.unpack_from("<4I", img, at + DESC_LEN * i) for i in range(4)]
    for i in range(2):
        if d[i][0] >= d[i][1] or d[i][0] >= BASE or d[i][1] >= BASE:
            return "none"
    if (d[0][0], d[0][1]) != (0, 0x3FFF) or (d[1][0], d[1][1]) != (0x4000, 0x7FFF):
        return "none"
    for a, b in BOOTROM_WHITELIST:
        if d[0][2] ^ d[0][3] == 0xFFFFFFFF and d[1][2] ^ d[1][3] == 0xFFFFFFFF and d[0][2] == a and d[1][2] == b:
            return "whitelisted"
    if d[0][2:] != d[2][2:] or d[1][2:] != d[3][2:]:
        raise Unsupported("bootrom-multipoint inconsistent")
    return "check"


def layout(img: bytes) -> dict[str, Any]:
    """Where every ME7 checksum of this image lives (raises Unsupported)."""

    length, pad = _work_length(img)
    if _u16(img, 0) == 0:
        raise Unsupported("begint met 0000 (geen volledige flash)")
    lay: dict[str, Any] = {"length": length, "pad": pad, "size": len(img)}
    # ROMSYS
    romsys = img[0x8000:0x8040]
    if romsys == b"\xff" * 0x40:
        lay["romsys"] = None
    else:
        r = struct.unpack_from("<16I", img, 0x8000)
        top = {K512: 0x87FFFF, M1: 0x8FFFFF}[length]
        if r[2] != 0x20 or r[3] != 0x38 or r[5] != top:
            raise Unsupported("ROMSYS-kop onbekend")
        param = None
        if BASE <= r[4] and r[4] - BASE < length:
            pr = _norm(length, r[12], r[13])
            if pr is None:
                raise Unsupported("ROMSYS-parametergebied ongeldig")
            param = (r[4] - BASE, pr[0], pr[1])
        prog_end = r[5] - BASE if BASE < r[5] and r[5] - BASE < length else length - 1
        lay["romsys"] = {"param": param, "prog_end": prog_end}
    lay["crctab"] = _find_crc_tables(img, length)
    lay["rsa"] = _find_rsa(img, length)
    lay.update(_find_main_crcs(img, length))
    lay["bg"] = _find_bg(img, length)
    # main program checksum
    needle = struct.pack("<4I", BASE, BASE + 0xFBFF, BASE + 0x20000, BASE + 0xF00FF)
    mask = struct.pack("<4I", 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFF700FF)
    hits = _search(img, length, needle, mask)
    tail = img[length - 0x20:length]
    if len(hits) == 1:
        a = struct.unpack_from("<4I", img, hits[0])
        r0, r1 = _norm(length, a[0], a[1]), _norm(length, a[2], a[3])
        if r0 is None or r1 is None or r0[0] == 0xFFFFFFFF or r1[0] == 0xFFFFFFFF:
            raise Unsupported("hoofdprogrammabereik ongeldig")
        lay["main"] = {"desc": hits[0], "at": length - 0x20, "ranges": [r0, r1]}
    elif tail[:0x1E] == b"\xff" * 0x1E and _u16(tail, 0x1E) == 0xA5A5:
        lay["main"] = None
    else:
        raise Unsupported("hoofdprogrammachecksum niet gevonden")
    # multipoint
    mp = []
    for which in (0, 1):
        at = _find_mp(img, length, which, lay["bg"])
        if not at:
            if which == 1:
                raise Unsupported("multipointtabel niet gevonden")
            continue
        boot = _bootrom(img, at) if which == 1 else "none"
        descs = []
        for k in range(MAX_MP):
            d = at + DESC_LEN * k
            if d + DESC_LEN >= length:
                raise Unsupported("multipointtabel loopt over het einde")
            s, e = struct.unpack_from("<II", img, d)
            is_boot = boot != "none" and k <= 1
            if not is_boot:
                if s != 0xFFFFFFFF and s < BASE and e < BASE:
                    continue  # internal flash, not in this file
                r = _norm(length, s, e)
                if r is None:
                    raise Unsupported("ongeldig multipointbereik")
                if r[0] == 0xFFFFFFFF:
                    break
            else:
                r = (s, e)
            descs.append({"at": d, "range": r, "white": is_boot and boot == "whitelisted"})
        mp.append(descs)
    lay["mp"] = mp
    return lay


# ----- the checks ----------------------------------------------------------------

def _items(lay: dict[str, Any]) -> list[dict[str, Any]]:
    """Every checksum as a computable item, in ME7Sum's order."""

    out: list[dict[str, Any]] = []
    rs = lay["romsys"]
    if rs:
        out.append({"name": "ROMSYS startup", "kind": "romsys_startup", "at": 0x8038})
        if rs["param"]:
            out.append({"name": "ROMSYS parameterpagina", "kind": "romsys_param", "at": rs["param"][0],
                        "range": rs["param"][1:]})
    for k, (s, e, o) in enumerate(lay["crc"]):
        if o:
            out.append({"name": f"hoofd-CRC {k}", "kind": "crc", "index": k, "at": o})
    if lay["csm"]:
        out.append({"name": "hoofdbytesom", "kind": "csm", "at": lay["csm"]})
    if rs:
        out.append({"name": "ROMSYS programmapagina's", "kind": "romsys_pages", "at": 0x803C,
                    "end": rs["prog_end"]})
    for at in lay["bg"]:
        out.append({"name": "achtergrondchecksum", "kind": "desc", "at": at})
    if lay["main"]:
        out.append({"name": "hoofdprogrammachecksum", "kind": "main", "at": lay["main"]["at"]})
    for t, table in enumerate(lay["mp"]):
        for d in table:
            if not d["white"]:
                out.append({"name": f"multipoint {t + 1}", "kind": "desc", "at": d["at"], "range": d["range"]})
    return out


def _crc_values(img, lay) -> dict[int, int]:
    seed, values = 0, {}
    pre = lay["crc"][0]
    for k, (s, e, _o) in enumerate(lay["crc"]):
        if s and e:
            value = zlib.crc32(bytes(img[s:e + 1]), seed) & 0xFFFFFFFF
            values[k] = value
            if pre[0] and pre[1]:
                seed = value
    return values


def _expected(img, lay, item, crcs=None) -> bytes:
    """The bytes the checksum field of ``item`` must hold for ``img``."""

    kind = item["kind"]
    if kind == "romsys_startup":
        return struct.pack("<I", (_u16(img, 0x8000) + _u16(img, 0xFFFE)) & 0xFFFFFFFF)
    if kind == "romsys_param":
        s, e = item["range"]
        return struct.pack("<I", (_u16(img, s) + _u16(img, e)) & 0xFFFFFFFF)
    if kind == "crc":
        return struct.pack("<I", (crcs or _crc_values(img, lay))[item["index"]])
    if kind == "csm":
        total = 0
        for s, e, _o in lay["crc"][1:]:
            if s and e:
                total += _sum8(img, s, e)
        total &= 0xFFFFFFFF
        return struct.pack("<II", total, total ^ 0xFFFFFFFF)
    if kind == "romsys_pages":
        total = 0
        for a, b in ((0, 0xFFFF), (0x20000, item["end"])):
            for addr in range(a, b, 8 * 1024):
                total += _u16(img, addr) + _u16(img, addr + 8 * 1024 - 2)
        return struct.pack("<I", total & 0xFFFFFFFF)
    if kind == "main":
        return _pair_sum(img, item["at"], lay["main"]["ranges"])
    if kind == "desc":
        r = item.get("range")
        if r is None:
            s, e = struct.unpack_from("<II", img, item["at"])
            r = (s - BASE, e - BASE)
        if r[0] == r[1]:
            return struct.pack("<II", 0, 0xFFFFFFFF)
        return _pair_sum(img, item["at"] + 8, [r])
    raise ValueError(kind)


def _pair_sum(img, at: int, ranges) -> bytes:
    """Word sum with the v/~v pair at ``at`` made consistent first (v + ~v
    words add up to a constant, so the stored value does not matter)."""

    work = img if isinstance(img, bytearray) else bytearray(img)
    saved = bytes(work[at:at + 8])
    v = _u32(work, at)
    work[at + 4:at + 8] = struct.pack("<I", v ^ 0xFFFFFFFF)
    total = sum(_sum16(work, s, e) for s, e in ranges) & 0xFFFFFFFF
    work[at:at + 8] = saved
    return struct.pack("<II", total, total ^ 0xFFFFFFFF)


def _field(item) -> tuple[int, int]:
    size = 8 if item["kind"] in ("csm", "main", "desc") else 4
    start = item["at"] + (8 if item["kind"] == "desc" else 0)
    return (start, start + size)


def _rsa_ok(img, rsa) -> bool:
    n = int.from_bytes(bytes(img[rsa["n"]:rsa["n"] + RSA_BLOCK]), "big")
    sig = int.from_bytes(bytes(img[rsa["s"]:rsa["s"] + RSA_BLOCK]), "big")
    if n == 0:
        return False
    blk = pow(sig, 3, n).to_bytes(RSA_BLOCK, "big")
    if blk[0] != 0 or blk[1] != 1:
        return False
    i = 2
    while blk[i] and i < RSA_BLOCK - 16:
        i += 1
    if i + 1 < 11 or blk[i] != 0:
        return False
    stored = blk[i + 1:i + 17]
    md5 = hashlib.md5()
    for s, e in rsa["md5"]:
        md5.update(bytes(img[s:e + 1]))
    return stored == md5.digest()


def check(img: bytes, lay: dict[str, Any] | None = None) -> dict[str, Any]:
    """{'items': [(name, (start, end), ok)], 'crctab': ok, 'rsa': ok|None}."""

    lay = lay or layout(img)
    work = bytearray(img[:lay["length"]])
    crcs = _crc_values(work, lay)
    items = []
    for item in _items(lay):
        f = _field(item)
        items.append((item["name"], f, bytes(work[f[0]:f[1]]) == _expected(work, lay, item, crcs)))
    tab = all(bytes(work[o:o + 1024]) == CRC_TABLE for o in lay["crctab"])
    rsa = _rsa_ok(work, lay["rsa"]) if lay["rsa"] else None
    return {"items": items, "crctab": tab, "rsa": rsa,
            "ok": all(ok for _n, _f, ok in items) and tab and rsa is not False}


def correct(original: bytes, output: bytes) -> tuple[bytes, dict[str, Any]]:
    """Recompute every ME7 checksum the tune broke.

    Report: ``ok`` (everything verifies afterwards), ``fields`` [(start, end))
    written, ``fixed`` count, ``reason`` when nothing was done."""

    report: dict[str, Any] = {"ok": False, "fields": [], "fixed": 0, "reason": "", "names": []}
    if len(original) != len(output):
        report["reason"] = "andere bestandsgrootte"
        return output, report
    try:
        lay = layout(original)
        before = check(original, lay)
        if not before["ok"]:
            report["reason"] = "het origineel klopt zelf niet"
            return output, report
        if layout(output) != lay:
            report["reason"] = "de tune veranderde de checksumindeling"
            return output, report
    except Unsupported as exc:
        report["reason"] = str(exc)
        return output, report
    length = lay["length"]
    work = bytearray(output[:length])
    if not all(bytes(work[o:o + 1024]) == CRC_TABLE for o in lay["crctab"]):
        report["reason"] = "de tune veranderde de CRC-tabel"
        return output, report
    if lay["rsa"] and not _rsa_ok(work, lay["rsa"]):
        report["reason"] = ("de tune wijzigt het door RSA ondertekende deel; dat kan niet zonder nieuwe "
                            "handtekening en de app ondertekent nooit opnieuw")
        return output, report
    items = _items(lay)
    for _ in range(MAX_PASSES):
        changed = False
        for item in items:
            f = _field(item)
            new = _expected(work, lay, item)
            if bytes(work[f[0]:f[1]]) != new:
                work[f[0]:f[1]] = new
                changed = True
        if not changed:
            break
    if lay["pad"] == "doubled":
        out = bytes(work) + bytes(work)
    elif lay["pad"] == "ff":
        out = bytes(work) + output[length:]
    else:
        out = bytes(work)
    after = check(out, lay)
    if not after["ok"] or (lay["rsa"] and not _rsa_ok(out[:length], lay["rsa"])):
        report["reason"] = "na correctie klopt nog niet alles"
        return output, report
    fields = []
    for item in items:
        f = _field(item)
        spans = [f] + ([(f[0] + length, f[1] + length)] if lay["pad"] == "doubled" else [])
        for a, b in spans:
            if out[a:b] != output[a:b]:
                fields.append((a, b))
                report["names"].append(item["name"])
    probe = bytearray(output)
    for a, b in fields:
        probe[a:b] = out[a:b]
    if bytes(probe) != out:
        report["reason"] = "interne fout: andere bytes dan checksumvelden gewijzigd"
        return output, report
    report.update(ok=True, fields=sorted(set(fields)), fixed=len(set(fields)), checked=len(items),
                  rsa=lay["rsa"] is not None)
    return out, report
