"""Map names from damos (ASAP2 / A2L files) for the changes of a tune.

An A2L describes one software: every calibration value or map
(CHARACTERISTIC) with its name, description and ECU address, and the
software stamp (EPK) with its address. When that stamp occurs in a file,
the A2L belongs to it and the offset between ECU address and file position
follows from where the stamp is found. The changed areas of a tune are then
named ("KFMIRL - Sollfuellung"), so they can be checked in WinOLS.

Damos files are downloaded data: they are only read as text, never run.
Only A2L is read; DAMOS .dam and WinOLS .kp are closed formats. An A2L
inside a zip is read straight from the zip; nothing is unpacked to disk.

The index holds only what recognising a file needs (stamp, stamp address,
a sample of addresses): thousands of damos would otherwise take many GB.
The full name list of each damos sits in its own small cache file and is
read only for the damos that fits the file at hand.
"""

from __future__ import annotations

import bisect
import gzip
import hashlib
import io
import json
import re
import zipfile
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

INDEX_FILE = "damos_index2.json.gz"   # version 1 (damos_index.json.gz) kept every name in memory
INDEX_VERSION = 2
CACHE_DIR = "damos_cache"
MIN_EPK = 8
SAMPLE = 256           # addresses per damos kept in the index, enough to tell the right stamp copy
NESTED_ZIP_LIMIT = 1 << 30
SEP = "::"             # "outer.zip::inner.zip::file.a2l"
_ZIP_ERRORS = (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, ValueError, KeyError, EOFError)
_BEGIN = re.compile(r'/begin\s+CHARACTERISTIC\s+(\S+)\s+"([^"]*)"\s+(\w+)\s+(0x[0-9A-Fa-f]+|\d+)')
_EPK = re.compile(r'^\s*EPK\s+"([^"]+)"')
_ADDR_EPK = re.compile(r'^\s*ADDR_EPK\s+(0x[0-9A-Fa-f]+|\d+)')


# ----- reading an A2L, loose or inside a zip ----------------------------------

def open_text(source: str | Path):
    """Text stream of an A2L; ``source`` is a path, or a zip path and member names joined by ``SEP``."""

    parts = str(source).split(SEP)
    if len(parts) == 1:
        return open(parts[0], "r", encoding="latin-1", errors="replace")
    archive = zipfile.ZipFile(parts[0])
    for inner in parts[1:-1]:
        if archive.getinfo(inner).file_size > NESTED_ZIP_LIMIT:
            raise OSError(f"te grote zip in zip: {inner}")
        archive = zipfile.ZipFile(io.BytesIO(archive.read(inner)))
    return io.TextIOWrapper(archive.open(parts[-1]), encoding="latin-1", errors="replace")


def read_text(source: str | Path) -> str:
    with open_text(source) as handle:
        return handle.read()


def source_stamp(source: str | Path) -> tuple[int, int]:
    """(mtime, size) of the file on disk that holds ``source``; for a zip member the size also carries its name."""

    parts = str(source).split(SEP)
    stat = Path(parts[0]).stat()
    if len(parts) == 1:
        return stat.st_mtime_ns, stat.st_size
    return stat.st_mtime_ns, (stat.st_size << 32) | zlib.crc32(SEP.join(parts[1:]).encode("utf-8", "replace"))


def a2l_sources(folders: Iterable[Path], zips: dict[str, Any] | None = None) -> list[str]:
    """Every A2L under ``folders``: loose files and members of zips (also a zip inside a zip).

    ``zips`` ({zip path: [mtime, size, members]}) remembers what each zip
    holds, so an unchanged zip is not opened again; it is updated in place.
    """

    found: list[str] = []
    zips = {} if zips is None else zips
    seen: set[str] = set()

    def members(archive: zipfile.ZipFile, prefix: str, depth: int, out: list[str]) -> None:
        for info in archive.infolist():
            low = info.filename.lower()
            if low.endswith(".a2l") and info.file_size > 0:
                out.append(prefix + SEP + info.filename)
            elif low.endswith(".zip") and depth < 2 and 0 < info.file_size <= NESTED_ZIP_LIMIT:
                try:
                    inner = zipfile.ZipFile(io.BytesIO(archive.read(info.filename)))
                    members(inner, prefix + SEP + info.filename, depth + 1, out)
                except _ZIP_ERRORS:
                    continue

    for folder in folders:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            low = path.suffix.lower()
            if low not in (".a2l", ".zip") or not path.is_file():
                continue
            if low == ".a2l":
                found.append(str(path))
                continue
            key = str(path)
            seen.add(key)
            try:
                stat = path.stat()
                cached = zips.get(key)
                if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                    found += cached[2]
                    continue
                inside: list[str] = []
                with zipfile.ZipFile(path) as archive:
                    members(archive, key, 1, inside)
            except _ZIP_ERRORS:
                inside = []
            zips[key] = [stat.st_mtime_ns, stat.st_size, inside]
            found += inside
    for key in [k for k in zips if k not in seen]:
        del zips[key]
    return found


def parse_a2l(source: str | Path) -> dict[str, Any]:
    """Stamp, stamp address and characteristics (address, name, description, type) of one A2L."""

    epk = None
    addr_epk = None
    maps: list[tuple[int, str, str, str]] = []
    pending = ""
    with open_text(source) as handle:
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
    return {"path": str(source), "epk": epk, "addr_epk": addr_epk, "maps": maps}


# ----- index -------------------------------------------------------------------

def _names_file(store_root: Path, source: str, stamp: tuple[int, int]) -> Path:
    key = hashlib.sha1(f"{source}|{stamp[0]}|{stamp[1]}|{INDEX_VERSION}".encode("utf-8", "replace")).hexdigest()
    return Path(store_root) / CACHE_DIR / f"names_{key}.json.gz"


def _index_one(job: tuple[str, str]) -> dict[str, Any] | None:
    """Index entry of one A2L (its names go to their own cache file); ``skip`` when it has no usable stamp."""

    source, store_root = job
    try:
        stamp = source_stamp(source)
        parsed = parse_a2l(source)
    except _ZIP_ERRORS:
        return None
    maps = parsed["maps"]
    if not (parsed["epk"] and len(parsed["epk"]) >= MIN_EPK and parsed["addr_epk"] is not None and maps):
        return {"path": source, "mtime": stamp[0], "size": stamp[1], "skip": True}
    names = _names_file(Path(store_root), source, stamp)
    try:
        names.parent.mkdir(parents=True, exist_ok=True)
        tmp = names.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps(maps).encode()))
        tmp.replace(names)
    except OSError:
        return None
    step = max(1, len(maps) // SAMPLE)
    return {"path": source, "mtime": stamp[0], "size": stamp[1], "epk": parsed["epk"],
            "addr_epk": parsed["addr_epk"], "n": len(maps), "names": str(names),
            "sample": [m[0] for m in maps[::step]]}


def cached_index(store_root: Path) -> list[dict[str, Any]]:
    """The index as it was last saved, without looking at the damos folders (quick; used while the library loads)."""

    try:
        data = json.loads(gzip.decompress((Path(store_root) / INDEX_FILE).read_bytes()))
        if data.get("version") != INDEX_VERSION:
            return []
        return [item for item in data["items"] if not item.get("skip")]
    except (OSError, ValueError, KeyError):
        return []


def build_index(folders: Iterable[Path], store_root: Path, *, workers: int = 1,
                log=None) -> list[dict[str, Any]]:
    """Index of every A2L under ``folders`` (re-read only when a file changed)."""

    store_root = Path(store_root)
    index_path = store_root / INDEX_FILE
    old: dict[str, Any] = {}
    zips: dict[str, Any] = {}
    try:
        data = json.loads(gzip.decompress(index_path.read_bytes()))
        if data.get("version") == INDEX_VERSION:
            old = {item["path"]: item for item in data["items"]}
            zips = data.get("zips", {})
    except (OSError, ValueError, KeyError):
        pass
    known_zips = {k: v[:2] for k, v in zips.items()}
    entries: list[dict[str, Any]] = []
    todo: list[str] = []
    for source in a2l_sources(folders, zips):
        cached = old.get(source)
        try:
            stamp = source_stamp(source)
        except OSError:
            continue
        if cached and (cached.get("mtime"), cached.get("size")) == stamp and (
                cached.get("skip") or Path(cached["names"]).is_file()):
            entries.append(cached)
        else:
            todo.append(source)

    def save() -> None:
        try:
            store_root.mkdir(parents=True, exist_ok=True)
            tmp = index_path.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(json.dumps({"version": INDEX_VERSION, "items": entries,
                                                      "zips": zips}).encode()))
            tmp.replace(index_path)
        except OSError:
            pass

    jobs = [(source, str(store_root)) for source in todo]
    if workers > 1 and len(jobs) > 1:
        from multiprocessing import Pool

        with Pool(workers, maxtasksperchild=50) as pool:
            for n, entry in enumerate(pool.imap_unordered(_index_one, jobs, chunksize=1), 1):
                if entry is not None:
                    entries.append(entry)
                if n % 100 == 0:
                    save()
                    if log:
                        log(f"damos-index: {n}/{len(jobs)} nieuwe A2L gelezen")
    else:
        for n, job in enumerate(jobs, 1):
            entry = _index_one(job)
            if entry is not None:
                entries.append(entry)
            if n % 100 == 0:  # a big new archive takes long: what is read is kept when the app closes
                save()
                if log:
                    log(f"damos-index: {n}/{len(jobs)} nieuwe A2L gelezen")
    if todo or len(entries) != len(old) or known_zips != {k: v[:2] for k, v in zips.items()}:
        save()
    return [e for e in entries if not e.get("skip")]


@lru_cache(maxsize=8)
def _names(path: str) -> tuple[tuple[int, str, str, str], ...]:
    return tuple(tuple(m) for m in json.loads(gzip.decompress(Path(path).read_bytes())))


def maps_of(item: dict[str, Any]) -> list[tuple[int, str, str, str]]:
    """(address, name, description, type) of every characteristic of an indexed damos, by address."""

    if "maps" in item:
        return item["maps"]
    try:
        return list(_names(item["names"]))
    except (OSError, ValueError, KeyError):
        return []


def _sample(item: dict[str, Any]) -> list[int]:
    if "sample" in item:
        return item["sample"]
    maps = item["maps"]
    return [m[0] for m in maps[::max(1, len(maps) // SAMPLE)]]


def match(data: bytes, items: list[dict[str, Any]]) -> tuple[dict[str, Any], int] | None:
    """(damos, file offset of ECU address 0) whose software stamp is in ``data``."""

    best = None
    for item in items:
        stamp = item["epk"].encode("latin-1", "replace")
        sample = _sample(item)
        at = data.find(stamp)
        while at >= 0:
            # The stamp can also occur as a copy in the program; the right one
            # puts (nearly) every characteristic of the damos inside the file.
            shift = at - item["addr_epk"]
            inside = sum(0 <= a + shift < len(data) for a in sample) / max(1, len(sample))
            # a read starts at a whole flash sector, so the right shift is a round number
            score = (shift % 0x10000 == 0, inside, len(stamp), item.get("n", 0))
            if inside >= 0.9 and (best is None or score > best[2]):
                best = (item, shift, score)
            at = data.find(stamp, at + 1)
    return (best[0], best[1]) if best else None


def names_for(changes: list[tuple[int, int]], item: dict[str, Any], shift: int,
              size: int) -> list[tuple[int, str, str]]:
    """(file offset, name, description) of the characteristic each changed area starts in."""

    maps = maps_of(item)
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


def label(item: dict[str, Any]) -> str:
    """File name of a damos, also inside a zip ("pakket.zip > x.a2l")."""

    parts = item["path"].split(SEP)
    return " > ".join([Path(parts[0]).name] + [Path(p).name for p in parts[1:]])


def note(data: bytes, changes: list[tuple[int, int]], items: list[dict[str, Any]], limit: int = 12) -> str:
    found = find(data, items)
    if found is None:
        return ""
    item, shift = found
    named = names_for(changes, item, shift, len(data))
    if not named:
        return ""
    shown = "; ".join(f"0x{at:X} {name}" + (f" ({text[:50]})" if text else "") for at, name, text in named[:limit])
    more = f" en {len(named) - limit} meer" if len(named) > limit else ""
    return (f"Damos {label(item)} past bij deze software (EPK '{item['epk'][:40]}'). Gewijzigde kaarten: "
            f"{shown}{more}.")


# ----- which library originals have a damos ---------------------------------

LIBRARY_FILE = "damos_originals.json.gz"
SCAN_VERSION = 2
_RUNS = re.compile(rb"[\x20-\x7e]{8,}")


def _light(item: dict[str, Any]) -> dict[str, Any]:
    """What ``match`` needs of an item (the full map list is large)."""

    return {"path": item["path"], "epk": item["epk"], "addr_epk": item["addr_epk"],
            "n": item.get("n", 0), "sample": _sample(item)}


def stamp_index(items: list[dict[str, Any]]) -> dict[bytes, list[dict[str, Any]]]:
    index: dict[bytes, list[dict[str, Any]]] = {}
    for item in items:
        index.setdefault(item["epk"][:MIN_EPK].encode("latin-1", "replace"), []).append(item)
    return index


_STAMPS: dict[str, Any] = {}


def find(data: bytes, items: list[dict[str, Any]],
         index: dict[bytes, list[dict[str, Any]]] | None = None) -> tuple[dict[str, Any], int] | None:
    """``match``, but only for damos whose stamp start occurs in a text run of ``data`` (fast)."""

    if index is None:  # made once for the list the app keeps
        held = _STAMPS.get("items")
        if held is not items or _STAMPS.get("size") != len(items):
            _STAMPS.update(index=stamp_index(items), size=len(items), items=items)
        index = _STAMPS["index"]
    found: dict[int, dict[str, Any]] = {}
    whole: set[int] = set()
    for run in _RUNS.finditer(data):
        text = run.group()
        for i in range(len(text) - MIN_EPK + 1):
            for item in index.get(text[i:i + MIN_EPK], ()):
                found[id(item)] = item
                # thousands of damos share the start of a stamp; only a whole stamp is worth a search of the file
                if id(item) not in whole and data.startswith(item["epk"].encode("latin-1", "replace"), run.start() + i):
                    whole.add(id(item))
    return match(data, [item for key, item in found.items() if key in whole]) if whole else None


_WORKER: dict[str, Any] = {}


def _scan_init(items: list[dict[str, Any]], root: str) -> None:
    _WORKER["items"], _WORKER["index"], _WORKER["root"] = items, stamp_index(items), Path(root)


def _scan_one(sha: str) -> tuple[str, str | None, int]:
    try:
        data = gzip.decompress((_WORKER["root"] / "originals" / f"{sha}.bin.gz").read_bytes())
    except OSError:
        return sha, None, 0
    hit = find(data, _WORKER["items"], _WORKER["index"])
    return (sha, hit[0]["path"], hit[1]) if hit else (sha, None, 0)


def library_damos(root: Path) -> dict[str, Any]:
    """{original sha: {"path": damos, "shift": offset}} found by ``scan_library``."""

    try:
        return json.loads(gzip.decompress((root / LIBRARY_FILE).read_bytes())).get("hits", {})
    except (OSError, ValueError):
        return {}


def scan_library(root: Path, items: list[dict[str, Any]], *, workers: int = 4, limit: int | None = None,
                 log=print) -> dict[str, Any]:
    """Find the damos of every library original.

    Only what is new is searched: originals not checked before, and, when
    damos were added, every original against the added damos only. Found
    damos are kept as long as their A2L is still there.
    """

    import sqlite3
    from multiprocessing import Pool

    root = Path(root)
    path = root / LIBRARY_FILE
    try:
        state = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError):
        state = {}
    if state.get("version") != SCAN_VERSION:  # version 1 searched with every damos at once: keep what it found
        state = {"hits": state.get("hits", {})} if state.get("version") == 1 else {}
    keys = {f"{i['path']}|{i.get('mtime')}": i for i in items}
    paths = {i["path"] for i in items}
    done = set(state.get("done", [])) & set(keys)            # damos every original was checked against
    hits = {sha: hit for sha, hit in state.get("hits", {}).items() if hit["path"] in paths}
    adding = sorted(set(keys) - done)
    if state.get("adding") == adding:                         # resume the search that was interrupted
        checked = set(state.get("checked", []))
    else:
        checked = set()
    state = {"version": SCAN_VERSION, "done": sorted(done), "adding": adding, "checked": [], "hits": hits}

    def save() -> None:
        state["checked"] = sorted(checked)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps(state).encode()))
        tmp.replace(path)

    if not adding:
        save()
        return hits
    db = sqlite3.connect(f"file:{root / 'library.sqlite3'}?mode=ro", uri=True, timeout=60)
    shas = [sha for (sha,) in db.execute("SELECT DISTINCT original_sha256 FROM pairs") if sha[:16] not in checked]
    db.close()
    if limit is not None:
        shas = shas[:limit]
    light = [_light(keys[key]) for key in adding]
    with Pool(workers, initializer=_scan_init, initargs=(light, str(root))) as pool:
        for n, (sha, damos_path, shift) in enumerate(pool.imap_unordered(_scan_one, shas, chunksize=16), 1):
            checked.add(sha[:16])
            if damos_path and sha not in hits:
                hits[sha] = {"path": damos_path, "shift": shift}
            if n % 2000 == 0:
                save()
                log(f"damos: {n}/{len(shas)} originelen bekeken, {len(hits)} met damos")
    if limit is None:
        state["done"], state["adding"] = sorted(done | set(adding)), []
        checked = set()
    save()
    return hits
