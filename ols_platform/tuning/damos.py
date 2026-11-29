"""Map names from damos (ASAP2 / A2L files) for the changes of a tune.

An A2L describes one software: every calibration value or map
(CHARACTERISTIC) with its name, description and ECU address, and the
software stamp (EPK) with its address. When that stamp occurs in a file,
the A2L belongs to it and the offset between ECU address and file position
follows from where the stamp is found. The changed areas of a tune are then
named ("KFMIRL - Sollfuellung"), so they can be checked in WinOLS.

Damos files are downloaded data: they are only read as text, never run.
Only A2L is read; DAMOS .dam and WinOLS .kp are closed formats.
"""

from __future__ import annotations

import bisect
import gzip
import json
import re
from pathlib import Path
from typing import Any, Iterable

INDEX_FILE = "damos_index.json.gz"
INDEX_VERSION = 1
MIN_EPK = 8
_BEGIN = re.compile(r'/begin\s+CHARACTERISTIC\s+(\S+)\s+"([^"]*)"\s+(\w+)\s+(0x[0-9A-Fa-f]+|\d+)')
_EPK = re.compile(r'^\s*EPK\s+"([^"]+)"')
_ADDR_EPK = re.compile(r'^\s*ADDR_EPK\s+(0x[0-9A-Fa-f]+|\d+)')


def parse_a2l(path: Path) -> dict[str, Any]:
    """Stamp, stamp address and characteristics (name, description, type, address) of one A2L."""

    epk = None
    addr_epk = None
    maps: list[tuple[int, str, str, str]] = []
    pending = ""
    with open(path, "r", encoding="latin-1", errors="replace") as handle:
        for line in handle:
            if epk is None:
                found = _EPK.match(line)
                if found:
                    epk = found.group(1).strip()
            if addr_epk is None:
                found = _ADDR_EPK.match(line)
                if found:
                    addr_epk = int(found.group(1), 0)
            if "/begin CHARACTERISTIC" in line or pending:
                pending = (pending + " " + line.strip()) if pending else line.strip()
                found = _BEGIN.search(pending)
                if found:
                    name, text, kind, address = found.groups()
                    maps.append((int(address, 0), name, text.strip(), kind))
                    pending = ""
                elif len(pending) > 2000:  # a header that never completes: skip it
                    pending = ""
    maps.sort()
    return {"path": str(path), "epk": epk, "addr_epk": addr_epk, "maps": maps}


def build_index(folders: Iterable[Path], store_root: Path) -> list[dict[str, Any]]:
    """Index of every A2L under ``folders`` (re-read only when a file changed)."""

    index_path = store_root / INDEX_FILE
    old: dict[str, Any] = {}
    try:
        data = json.loads(gzip.decompress(index_path.read_bytes()))
        if data.get("version") == INDEX_VERSION:
            old = {item["path"]: item for item in data["items"]}
    except (OSError, ValueError, KeyError):
        pass
    items = []
    for folder in folders:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if path.suffix.lower() != ".a2l" or not path.is_file():
                continue
            stamp = path.stat().st_mtime_ns
            cached = old.get(str(path))
            if cached and cached.get("mtime") == stamp:
                items.append(cached)
                continue
            try:
                parsed = parse_a2l(path)
            except OSError:
                continue
            if parsed["epk"] and len(parsed["epk"]) >= MIN_EPK and parsed["addr_epk"] is not None and parsed["maps"]:
                parsed["mtime"] = stamp
                items.append(parsed)
    try:
        store_root.mkdir(parents=True, exist_ok=True)
        index_path.write_bytes(gzip.compress(json.dumps({"version": INDEX_VERSION, "items": items}).encode()))
    except OSError:
        pass
    return items


def match(data: bytes, items: list[dict[str, Any]]) -> tuple[dict[str, Any], int] | None:
    """(damos, file offset of ECU address 0) whose software stamp is in ``data``."""

    best = None
    for item in items:
        stamp = item["epk"].encode("latin-1", "replace")
        sample = item["maps"][::max(1, len(item["maps"]) // 2000)]
        at = data.find(stamp)
        while at >= 0:
            # The stamp can also occur as a copy in the program; the right one
            # puts (nearly) every characteristic of the damos inside the file.
            shift = at - item["addr_epk"]
            inside = sum(0 <= m[0] + shift < len(data) for m in sample) / max(1, len(sample))
            # a read starts at a whole flash sector, so the right shift is a round number
            score = (shift % 0x10000 == 0, inside, len(stamp))
            if inside >= 0.9 and (best is None or score > best[2]):
                best = (item, shift, score)
            at = data.find(stamp, at + 1)
    return (best[0], best[1]) if best else None


def names_for(changes: list[tuple[int, int]], item: dict[str, Any], shift: int,
              size: int) -> list[tuple[int, str, str]]:
    """(file offset, name, description) of the characteristic each changed area starts in."""

    maps = item["maps"]
    starts = [m[0] + shift for m in maps]
    out = []
    seen = set()
    for start, _end in changes:
        i = bisect.bisect_right(starts, start) - 1
        if i < 0 or not 0 <= starts[i] < size:
            continue
        nxt = starts[i + 1] if i + 1 < len(starts) else starts[i] + 0x1000
        if start >= nxt or start - starts[i] > 0x1000:
            continue  # between characteristics: not named
        name = maps[i][1]
        if name not in seen:
            seen.add(name)
            out.append((starts[i], name, maps[i][2]))
    return out


def note(data: bytes, changes: list[tuple[int, int]], items: list[dict[str, Any]], limit: int = 12) -> str:
    found = match(data, items)
    if found is None:
        return ""
    item, shift = found
    named = names_for(changes, item, shift, len(data))
    if not named:
        return ""
    shown = "; ".join(f"0x{at:X} {name}" + (f" ({text[:50]})" if text else "") for at, name, text in named[:limit])
    more = f" en {len(named) - limit} meer" if len(named) > limit else ""
    return (f"Damos {Path(item['path']).name} past bij deze software (EPK '{item['epk'][:40]}'). Gewijzigde kaarten: "
            f"{shown}{more}.")
