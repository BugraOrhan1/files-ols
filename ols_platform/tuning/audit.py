"""Tunes of the library that must not be used as an example.

5 Dec 2026, from the car: a BMW G20 (MG1CS201) Stage 1 made the car not move. The transfer had put every change
in the right place; the example itself was faulty: its tuner filled a block that started seven values in front
of the map, over parameters that are no part of it. Two things follow:

* ``afgekeurd.json`` in the library names examples that failed on a car or in an audit; they are never used.
* :func:`fill_overrun` finds that kind of fault in any example: a block filled with one value that also covers
  cells whose factory value is a stranger to the map (0xFFFF, or far below the rest) at its edge.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

REJECTED_FILE = "afgekeurd.json"
FILL_CELLS = 16        # a filled block is at least this many equal 16-bit cells
EDGE_CELLS = 10        # strangers are looked for in this many cells at each end
STRANGERS = 2          # at least this many of them make an overrun
FAR_BELOW = 8          # a factory value this many times below the block's median is no part of the map
_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def rejected(root: Path | str | None) -> dict[str, str]:
    """{pair_id: why} of the examples that are never used; re-read when the file changes."""

    if root is None:
        return {}
    path = Path(root) / REJECTED_FILE
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    cached = _CACHE.get(str(path))
    if cached is None or cached[0] != stamp:
        try:
            pairs = json.loads(path.read_text(encoding="utf-8")).get("pairs", {})
        except (OSError, ValueError):
            pairs = {}
        cached = _CACHE[str(path)] = (stamp, {str(k): str(v) for k, v in pairs.items()})
    return cached[1]


def proven(root: Path | str | None) -> dict[str, dict[str, str]]:
    """{sha256 of a file the user flashed: {'donor_original': sha256, 'note': text}}: the example whose tune
    drove well on that very car. For that file it is used first."""

    if root is None:
        return {}
    try:
        return json.loads((Path(root) / REJECTED_FILE).read_text(encoding="utf-8")).get("proven", {})
    except (OSError, ValueError):
        return {}


def proven_for(root: Path | str | None, input_sha256: str, profile: str) -> dict[str, str] | None:
    """What drove on this very car with this tuning; without one of its own: the general entry of the file."""

    entry = proven(root).get(input_sha256)
    return entry and (entry.get("per_profile", {}).get(profile) or entry)


def set_proven(root: Path | str, input_sha256: str, donor_original: str, note: str,
               output_sha256: str | None = None, profile: str | None = None) -> None:
    """``output_sha256``: the very file that drove; a made tune equal to it is shown as proven on the car.
    With ``profile`` it is kept next to what drove with another tuning on the same car."""

    path = Path(root) / REJECTED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    entry = {"donor_original": donor_original, "note": note} | (
        {"output_sha256": output_sha256} if output_sha256 else {})
    known = data.setdefault("proven", {})
    old = known.get(input_sha256, {})
    if profile and old:
        old.setdefault("per_profile", {})[profile] = entry
    else:
        known[input_sha256] = entry | ({"per_profile": {profile: entry}} if profile else
                                       {"per_profile": old["per_profile"]} if "per_profile" in old else {})
    tmp = path.with_suffix(".nieuw")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def reject(root: Path | str, pair_ids: dict[str, str]) -> int:
    """Add examples to the list; returns how many are new."""

    path = Path(root) / REJECTED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    pairs = data.setdefault("pairs", {})
    new = sum(1 for k in pair_ids if k not in pairs)
    pairs.update(pair_ids)
    tmp = path.with_suffix(".nieuw")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return new


def _runs(values: list[int]) -> list[tuple[int, int]]:
    """(first, end) of every run of FILL_CELLS or more equal values."""

    out, start = [], 0
    for i in range(1, len(values) + 1):
        if i == len(values) or values[i] != values[start]:
            if i - start >= FILL_CELLS:
                out.append((start, i))
            start = i
    return out


def fill_overrun(original: bytes, tuned: bytes, regions: list[tuple[int, int]]) -> list[dict[str, Any]]:
    """Blocks of ``tuned`` filled with one value that run over cells that are no part of the map.

    ``regions`` are the (start, end) the tune changed. A filled block is judged with the cells around it that
    the tune set to the same value; a stranger is a factory 0xFFFF, or a factory value FAR_BELOW times under
    the median of the block, within EDGE_CELLS of an end. The byte order is the one in which the factory
    values of the region are smoothest."""

    found = []
    for start, end in regions:
        start -= start % 2
        if end - start < 2 * FILL_CELLS:
            continue
        count = (end - start) // 2
        views = {fmt: [struct.unpack_from(fmt, original, start + 2 * i)[0] for i in range(count)] for fmt in ("<H", ">H")}
        # the byte order of the map: the one in which neighbouring factory values lie closest together
        rough = {fmt: sum(abs(a - b) for a, b in zip(v, v[1:])) for fmt, v in views.items()}
        for fmt in (min(rough, key=rough.get),):
            new = [struct.unpack_from(fmt, tuned, start + 2 * i)[0] for i in range(count)]
            old = views[fmt]
            hit = None
            for first, last in _runs(new):
                value = new[first]
                block = sorted(v for v in old[first:last] if v != 0xFFFF)
                if value == 0 or value >= 0xFF00 or len(block) < FILL_CELLS // 2:
                    continue
                median = block[len(block) // 2]
                if median < 64 or not median / 4 <= value <= median * 4:
                    continue  # a switch block or a fill far from the map's own values says nothing
                edge = list(range(first, min(first + EDGE_CELLS, last))) + list(range(max(first, last - EDGE_CELLS), last))
                strangers = sorted({i for i in edge if old[i] == 0xFFFF or old[i] * FAR_BELOW < median})
                # a map may hold low values of its own (a limiter map starts near zero); an overwritten 0xFFFF
                # is never part of a map, so one must be among them (5,300 of 6,300 first BMW findings were
                # diesel limiter maps filled on purpose)
                if len(strangers) >= STRANGERS and any(old[i] == 0xFFFF for i in strangers):
                    hit = {"start": start + 2 * first, "cells": last - first, "value": value, "order": fmt,
                           "strangers": [(start + 2 * i, old[i]) for i in strangers][:8], "median": median}
                    break
            if hit:
                found.append(hit)
                break
    return found


def overrun_confirmed(original: bytes, tuned: bytes, hit: dict[str, Any],
                      others: list[tuple[bytes, bytes]]) -> dict[str, int]:
    """Do other tunes of the same software say the filled block ran over cells that are no part of the map?

    ``others`` are (original, tuned) of other examples. One counts only when its factory bytes of the whole
    block equal ours (same software at the same address), it changes at least half of the block's own cells
    (it tunes this map) and its changes there differ from ours (a copy is no opinion). ``keeps`` are those
    that leave every stranger cell as the factory set it, ``touches`` those that change one too."""

    start, end = hit["start"], hit["start"] + 2 * hit["cells"]
    strangers = [address for address, _value in hit["strangers"]]
    own = [a for a in range(start, end, 2) if a not in strangers]
    seen = {tuned[start:end]}
    result = {"keeps": 0, "touches": 0}
    for other_original, other_tuned in others:
        if len(other_original) < end or other_original[start:end] != original[start:end]:
            continue
        block = other_tuned[start:end]
        if block in seen:
            continue
        seen.add(block)
        changed = sum(1 for a in own if other_tuned[a:a + 2] != other_original[a:a + 2])
        if changed * 2 < len(own):
            continue
        kept = all(other_tuned[a:a + 2] == other_original[a:a + 2] for a in strangers)
        result["keeps" if kept else "touches"] += 1
    return result


def _audit_originals(job: tuple[str, list[tuple[str, list[str]]]]) -> list[dict[str, Any]]:
    from .learn import diff_regions
    from .library import load_pair

    root, originals = job
    out = []
    for _sha, pair_ids in originals:
        cache: dict[str, bytes] = {}
        for pair_id in pair_ids:
            try:
                pair = load_pair(Path(root), pair_id, cache)
            except (OSError, ValueError, KeyError, EOFError):
                continue
            hits = fill_overrun(pair.original, pair.tuned, diff_regions(pair.original, pair.tuned, 8))
            if hits:
                out.append({"pair_id": pair_id, "tuned_sha256": pair.record.get("tuned_sha256"),
                            "project": pair.record.get("project_name"), "version": pair.record.get("tuned_version_name"),
                            "vehicle": pair.record.get("vehicle"), "family": pair.family_key, "profile": pair.profile,
                            "hits": hits})
    return out


def audit_library(root: Path | str, original_shas: set[str] | None = None, *, workers: int = 12,
                  out: Path | str | None = None, progress=None) -> dict[str, int]:
    """Run :func:`fill_overrun` over the examples of the library (of ``original_shas`` only when given); the
    findings go to ``out`` (JSON lines). Nothing is rejected here."""

    import sqlite3
    from concurrent.futures import ProcessPoolExecutor

    root = Path(root)
    say = progress or (lambda message: None)
    db = sqlite3.connect(f"file:{(root / 'library.sqlite3').as_posix()}?mode=ro", uri=True)
    by: dict[str, list[str]] = {}
    for pair_id, sha, name in db.execute("SELECT pair_id, original_sha256, tuned_version_name FROM pairs"):
        if (original_shas is None or sha in original_shas) and not (name or "").startswith("afgeleid:"):
            by.setdefault(sha, []).append(pair_id)
    db.close()
    items = sorted(by.items())
    jobs = [(str(root), items[i:i + 50]) for i in range(0, len(items), 50)]
    stats = {"originals": len(items), "pairs": sum(len(v) for v in by.values()), "flagged": 0}
    handle = open(out, "w", encoding="utf-8") if out else None
    done = 0
    with ProcessPoolExecutor(max(1, workers)) as pool:
        for rows in pool.map(_audit_originals, jobs):
            done += 50
            stats["flagged"] += len(rows)
            if handle:
                for row in rows:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
            if done % 5000 == 0:
                say(f"Controle: {done} van {len(items)} originelen, {stats['flagged']} verdacht.")
    if handle:
        handle.close()
    return stats
