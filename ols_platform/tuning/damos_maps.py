"""Maps from a damos (A2L): where each characteristic sits in a file, its size, cell type and axes.

``damos.py`` only reads names and addresses (to name the changes of a tune).
This module reads enough of an A2L to cut every map out of a file: the
record layout (cell type, axis points, stored axis lengths), the axes
(standard, shared ``COM_AXIS`` or fixed) and the conversion to physical
values. With that a map can be found *by name* in a file of other software
that has its own damos, which is what ``damos_test`` builds on.

A2L files are downloaded data: they are only read as text, never run.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import struct
from pathlib import Path
from typing import Any

CACHE_DIR = "damos_cache"
CACHE_VERSION = 2  # 2: unit of each conversion (burble: degrees of ignition)
SIZES = {"UBYTE": 1, "SBYTE": 1, "UWORD": 2, "SWORD": 2, "ULONG": 4, "SLONG": 4,
         "A_UINT64": 8, "A_INT64": 8, "FLOAT32_IEEE": 4, "FLOAT64_IEEE": 8}
FORMATS = {"UBYTE": "B", "SBYTE": "b", "UWORD": "H", "SWORD": "h", "ULONG": "I", "SLONG": "i",
           "A_UINT64": "Q", "A_INT64": "q", "FLOAT32_IEEE": "f", "FLOAT64_IEEE": "d"}
MAX_POINTS = 256       # a stored axis length above this is not a length: the layout was misread
MAX_CELLS = 0x2000

# a quote inside a string is written twice ("") or escaped (\")
_TOKEN = re.compile(r'"((?:[^"\\]|\\.|"")*)"|/\*.*?\*/|//[^\n]*|(\S+)', re.S)


def _tokens(text: str):
    for found in _TOKEN.finditer(text):
        if found.group(1) is not None:
            yield ("s", found.group(1))
        elif found.group(2) is not None:
            yield ("w", found.group(2))


def _number(word: str) -> float | int | None:
    try:
        return int(word, 0)
    except ValueError:
        try:
            return float(word)
        except ValueError:
            return None


def parse_details(path: Path) -> dict[str, Any]:
    """Characteristics, axis point objects, record layouts and conversions of one A2L."""

    from .damos import read_text

    text = read_text(path)  # a loose A2L or one inside a zip
    tokens = list(_tokens(text))
    del text
    out: dict[str, Any] = {"byte_order": "little", "align": {"UBYTE": 1, "SBYTE": 1, "UWORD": 2, "SWORD": 2},
                           "characteristics": {}, "axis_pts": {}, "layouts": {}, "conversions": {}}
    i, n = 0, len(tokens)
    stack: list[str] = []

    def words(start: int, count: int) -> tuple[list[str], int]:
        got, j = [], start
        while j < n and len(got) < count:
            got.append(tokens[j][1])
            j += 1
        return got, j

    while i < n:
        kind, word = tokens[i]
        if kind == "w" and word == "/begin" and i + 1 < n:
            block = tokens[i + 1][1]
            stack.append(block)
            i += 2
            if block == "CHARACTERISTIC":
                head, i = words(i, 9)
                if len(head) < 9:
                    break
                item = {"desc": head[1], "type": head[2], "address": _number(head[3]), "layout": head[4],
                        "conv": head[6], "lower": _number(head[7]), "upper": _number(head[8]), "axes": [],
                        "number": None, "dims": None}
                out["characteristics"][head[0]] = item
                i = _body(tokens, i, item, out)
                stack.pop()
            elif block == "AXIS_PTS":
                head, i = words(i, 10)
                if len(head) < 10:
                    break
                out["axis_pts"][head[0]] = {"address": _number(head[2]), "layout": head[4], "conv": head[6],
                                            "max": _number(head[7]) or 0}
            elif block == "RECORD_LAYOUT":
                name = tokens[i][1]
                i, layout = _layout(tokens, i + 1)
                out["layouts"][name] = layout
                stack.pop()
            elif block == "COMPU_METHOD":
                head, i = words(i, 5)
                if len(head) < 5:
                    break
                conv = {"kind": head[2], "coeffs": None, "unit": head[4]}
                j = i
                while j < n and not (tokens[j][1] == "/end" and j + 1 < n and tokens[j + 1][1] == "COMPU_METHOD"):
                    if tokens[j][1] in ("COEFFS", "COEFFS_LINEAR"):
                        size = 6 if tokens[j][1] == "COEFFS" else 2
                        vals = [_number(tokens[j + k][1]) for k in range(1, size + 1)]
                        if all(v is not None for v in vals):
                            conv["coeffs"] = (tokens[j][1], vals)
                    j += 1
                out["conversions"][head[0]] = conv
                i = j + 2
                stack.pop()
            elif block == "MOD_COMMON":
                j = i
                while j < n and not (tokens[j][1] == "/end" and j + 1 < n and tokens[j + 1][1] == "MOD_COMMON"):
                    w = tokens[j][1]
                    if w == "BYTE_ORDER" and j + 1 < n:
                        out["byte_order"] = "big" if tokens[j + 1][1] in ("MSB_FIRST", "BIG_ENDIAN") else "little"
                    elif w in ("ALIGNMENT_WORD", "ALIGNMENT_LONG", "ALIGNMENT_BYTE") and j + 1 < n:
                        value = _number(tokens[j + 1][1]) or 1
                        types = {"ALIGNMENT_BYTE": ("UBYTE", "SBYTE"), "ALIGNMENT_WORD": ("UWORD", "SWORD"),
                                 "ALIGNMENT_LONG": ("ULONG", "SLONG", "FLOAT32_IEEE")}[w]
                        for t in types:
                            out["align"][t] = value
                    j += 1
                i = j + 2
                stack.pop()
            continue
        if kind == "w" and word == "/end":
            if stack:
                stack.pop()
            i += 2
            continue
        i += 1
    return out


def _body(tokens, i: int, item: dict[str, Any], out: dict[str, Any]) -> int:
    """Rest of a CHARACTERISTIC block (axes, NUMBER, MATRIX_DIM) up to its /end."""

    n = len(tokens)
    depth = 0
    while i < n:
        word = tokens[i][1]
        if word == "/begin":
            block = tokens[i + 1][1] if i + 1 < n else ""
            if block == "AXIS_DESCR":
                head = [tokens[i + 2 + k][1] for k in range(6) if i + 2 + k < n]
                axis = {"attr": head[0] if head else "", "conv": head[2] if len(head) > 2 else "",
                        "max": _number(head[3]) if len(head) > 3 else 0, "ref": None, "fix": None}
                j = i + 8
                while j < n and not (tokens[j][1] == "/end" and j + 1 < n and tokens[j + 1][1] == "AXIS_DESCR"):
                    w = tokens[j][1]
                    if w == "AXIS_PTS_REF" and j + 1 < n:
                        axis["ref"] = tokens[j + 1][1]
                    elif w in ("FIX_AXIS_PAR", "FIX_AXIS_PAR_DIST") and j + 3 < n:
                        axis["fix"] = _number(tokens[j + 3][1])
                    elif w == "/begin" and j + 1 < n and tokens[j + 1][1] == "FIX_AXIS_PAR_LIST":
                        k = j + 2
                        count = 0
                        while k < n and tokens[k][1] != "/end":
                            count += 1
                            k += 1
                        axis["fix"] = count
                        j = k + 1
                    j += 1
                item["axes"].append(axis)
                i = j + 2
                continue
            depth += 1
            i += 2
            continue
        if word == "/end":
            if depth == 0:
                return i + 2
            depth -= 1
            i += 2
            continue
        if word == "NUMBER" and i + 1 < n:
            item["number"] = _number(tokens[i + 1][1])
        elif word == "MATRIX_DIM" and i + 1 < n:
            dims = []
            for k in range(1, 4):
                value = _number(tokens[i + k][1]) if i + k < n else None
                if not isinstance(value, int):
                    break
                dims.append(value)
            item["dims"] = dims
        i += 1
    return i


def _layout(tokens, i: int) -> tuple[int, dict[str, Any]]:
    n = len(tokens)
    items: list[tuple[int, str, str]] = []
    fixed: dict[str, int] = {}
    while i < n and tokens[i][1] != "/end":
        word = tokens[i][1]
        if word in ("FNC_VALUES", "AXIS_PTS_X", "AXIS_PTS_Y", "NO_AXIS_PTS_X", "NO_AXIS_PTS_Y",
                    "SRC_ADDR_X", "SRC_ADDR_Y", "RIP_ADDR_X", "RIP_ADDR_Y", "RIP_ADDR_W", "OFFSET_X", "OFFSET_Y",
                    "SHIFT_OP_X", "SHIFT_OP_Y", "DIST_OP_X", "DIST_OP_Y", "IDENTIFICATION", "NO_RESCALE_X",
                    "RESERVED") and i + 2 < n:
            position = _number(tokens[i + 1][1])
            dtype = tokens[i + 2][1]
            if word == "RESERVED":
                dtype = {"BYTE": "UBYTE", "WORD": "UWORD", "LONG": "ULONG"}.get(dtype, dtype)
            if isinstance(position, int):
                items.append((position, word, dtype))
            i += 3
            continue
        if word in ("FIX_NO_AXIS_PTS_X", "FIX_NO_AXIS_PTS_Y") and i + 1 < n:
            value = _number(tokens[i + 1][1])
            if isinstance(value, int):
                fixed[word[-1]] = value
            i += 2
            continue
        i += 1
    items.sort()
    return i + 2, {"items": items, "fixed": fixed}


# ----- cache ----------------------------------------------------------------

def details(path: str | Path, store_root: Path | None) -> dict[str, Any]:
    """``parse_details`` of an A2L, cached next to the library (parsing a large A2L takes seconds)."""

    from .damos import source_stamp

    path = str(path)
    cache = None
    if store_root is not None:
        mtime, size = source_stamp(path)
        key = hashlib.sha1(f"{path}|{mtime}|{size}|{CACHE_VERSION}".encode("utf-8", "replace")).hexdigest()
        cache = Path(store_root) / CACHE_DIR / f"{key}.json.gz"
        try:
            return json.loads(gzip.decompress(cache.read_bytes()))
        except (OSError, ValueError):
            pass
    parsed = parse_details(path)
    if cache is not None:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(json.dumps(parsed).encode()))
            tmp.replace(cache)
        except OSError:
            pass
    return parsed


# ----- maps in a file -------------------------------------------------------

def _aligned(at: int, dtype: str, align: dict[str, int]) -> int:
    step = align.get(dtype, SIZES.get(dtype, 1))
    return at if step <= 1 else (at + step - 1) // step * step


def _read(data: bytes, at: int, dtype: str, count: int, order: str) -> list[float] | None:
    size = SIZES.get(dtype)
    if size is None or at < 0 or at + size * count > len(data):
        return None
    return list(struct.unpack_from(("<" if order == "little" else ">") + FORMATS[dtype] * count, data, at))


def _axis_pts(data: bytes, ref: dict[str, Any], d: dict[str, Any], shift: int) -> dict[str, Any] | None:
    """Points of a shared axis object (AXIS_PTS)."""

    layout = d["layouts"].get(ref["layout"])
    if layout is None or ref["address"] is None:
        return None
    at = ref["address"] + shift
    count = layout["fixed"].get("X") or ref["max"]
    axis_at = dtype = None
    for _pos, what, kind in layout["items"]:
        at = _aligned(at, kind, d["align"])
        if what == "NO_AXIS_PTS_X":
            stored = _read(data, at, kind, 1, d["byte_order"])
            if stored is None:
                return None
            count = int(stored[0])
            at += SIZES.get(kind, 0)
        elif what == "AXIS_PTS_X":
            axis_at, dtype = at, kind
            at += SIZES.get(kind, 0) * max(count, 0)
        else:
            at += SIZES.get(kind, 0)
    if axis_at is None or not 0 < count <= max(ref["max"], 1) or count > MAX_POINTS:
        return None
    return {"offset": axis_at, "count": count, "dtype": dtype}


def locate(data: bytes, name: str, d: dict[str, Any], shift: int) -> dict[str, Any] | None:
    """Position, size, cell type and axes of characteristic ``name`` in ``data`` (or None)."""

    item = d["characteristics"].get(name)
    if item is None or item["address"] is None:
        return None
    layout = d["layouts"].get(item["layout"])
    if layout is None:
        return None
    kind = item["type"]
    if kind not in ("VALUE", "CURVE", "MAP", "VAL_BLK"):
        return None
    order, align = d["byte_order"], d["align"]
    axes_desc = item["axes"]
    counts: dict[str, int] = {}
    axes: dict[str, dict[str, Any] | None] = {}
    for letter, axis in zip("XY", axes_desc):
        if axis["attr"] == "COM_AXIS":
            ref = d["axis_pts"].get(axis["ref"] or "")
            found = _axis_pts(data, ref, d, shift) if ref else None
            if found is None:
                return None
            counts[letter], axes[letter] = found["count"], found
        elif axis["attr"] in ("FIX_AXIS",):
            if not axis["fix"]:
                return None
            counts[letter], axes[letter] = int(axis["fix"]), None
        elif axis["attr"] == "STD_AXIS":
            counts[letter] = layout["fixed"].get(letter) or int(axis["max"] or 0)
        else:
            return None  # CURVE_AXIS / RES_AXIS: not supported
    at = item["address"] + shift
    data_at = dtype = None
    for _pos, what, cell in layout["items"]:
        at = _aligned(at, cell, align)
        size = SIZES.get(cell, 0)
        if what in ("NO_AXIS_PTS_X", "NO_AXIS_PTS_Y"):
            stored = _read(data, at, cell, 1, order)
            if stored is None:
                return None
            letter = what[-1]
            maximum = next((int(a["max"] or 0) for l, a in zip("XY", axes_desc) if l == letter), 0)
            if not 0 < stored[0] <= max(maximum, 1) or stored[0] > MAX_POINTS:
                return None
            counts[letter] = int(stored[0])
            at += size
        elif what in ("AXIS_PTS_X", "AXIS_PTS_Y"):
            letter = what[-1]
            axes[letter] = {"offset": at, "count": counts.get(letter, 0), "dtype": cell}
            at += size * counts.get(letter, 0)
        elif what == "FNC_VALUES":
            data_at, dtype = at, cell
            if kind == "VALUE":
                cells = 1
            elif kind == "VAL_BLK":
                dims = item["dims"] or ([item["number"]] if item["number"] else [])
                cells = 1
                for dim in dims:
                    cells *= dim
            else:
                cells = counts.get("X", 0) * (counts.get("Y", 1) if kind == "MAP" else 1)
            at += size * cells
        else:
            at += size
    if data_at is None or dtype not in SIZES:
        return None
    if kind == "VALUE":
        columns, rows = 1, 1
    elif kind == "VAL_BLK":
        dims = item["dims"] or ([item["number"]] if item["number"] else [0])
        columns, rows = dims[0], (dims[1] if len(dims) > 1 else 1)
    else:
        columns, rows = counts.get("X", 0), (counts.get("Y", 1) if kind == "MAP" else 1)
    cells = columns * rows
    if not 0 < cells <= MAX_CELLS or data_at + cells * SIZES[dtype] > len(data):
        return None
    return {"name": name, "desc": item["desc"], "kind": kind, "offset": data_at, "dtype": dtype,
            "columns": columns, "rows": rows, "size": cells * SIZES[dtype], "order": order,
            "conv": d["conversions"].get(item["conv"]), "lower": item["lower"], "upper": item["upper"],
            "axes": [a for l, a in sorted(axes.items()) if a is not None]}


def cells(data: bytes, where: dict[str, Any]) -> list[float] | None:
    return _read(data, where["offset"], where["dtype"], where["columns"] * where["rows"], where["order"])


def axis_values(data: bytes, where: dict[str, Any], order: str) -> list[list[float]]:
    return [_read(data, a["offset"], a["dtype"], a["count"], order) or [] for a in where["axes"]]


def to_physical(conv: dict[str, Any] | None) -> tuple[float, float] | None:
    """(factor, offset) when the conversion is linear (phys = factor * raw + offset), else None."""

    if conv is None:
        return None
    if conv["kind"] == "IDENTICAL":
        return 1.0, 0.0
    if not conv.get("coeffs"):
        return None
    what, c = conv["coeffs"]
    if what == "COEFFS_LINEAR":
        return float(c[0]), float(c[1])
    a, b, cc, dd, e, f = (float(v) for v in c)
    # RAT_FUNC: raw = (a*x^2 + b*x + c) / (d*x^2 + e*x + f); linear when a = d = e = 0
    if a == 0 and dd == 0 and e == 0 and b != 0 and f != 0:
        return f / b, -cc / b
    return None


def changed_characteristics(original: bytes, tuned: bytes, d: dict[str, Any], shift: int,
                            regions: list[tuple[int, int]] | None = None) -> list[dict[str, Any]]:
    """The characteristics (located) whose cells differ between ``original`` and ``tuned``."""

    import bisect

    if regions is None:
        from .maps import changed_regions

        regions = changed_regions(original, tuned)
    if not regions:
        return []
    names = sorted(((item["address"] + shift, name) for name, item in d["characteristics"].items()
                    if isinstance(item["address"], int)))
    starts = [s for s, _n in names]
    out, seen = [], set()
    for r0, r1 in regions:
        # every characteristic starting before the end of this region and not far before its start
        lo = bisect.bisect_left(starts, r0 - 0x1000)
        hi = bisect.bisect_right(starts, r1)
        for k in range(lo, hi):
            name = names[k][1]
            if name in seen:
                continue
            where = locate(original, name, d, shift)
            if where is None or where["offset"] > r1 or where["offset"] + where["size"] <= r0:
                continue
            seen.add(name)
            if original[where["offset"]:where["offset"] + where["size"]] != tuned[where["offset"]:where["offset"] + where["size"]]:
                out.append(where)
    return out
