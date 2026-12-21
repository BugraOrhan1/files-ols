"""Stage 1 / Stage 2 TEST by map name, for software the library has no tune of.

The library has real tunes of many software versions. When the customer's
file has a damos (A2L) and library tunes exist of *other* software whose
damos shares most map names (the same ECU type), the maps those tunes
change can be found by name in the customer's file, even when the files
themselves look nothing alike. Per map:

- only maps that most of those tunes change are taken (consensus);
- the change is carried over in physical units: as a ratio for maps of
  positive quantities, as a difference otherwise (e.g. ignition angles);
  when the customer's map has other axis points, the change is read off
  the donor map at those points (bilinear, never beyond its edges);
- the result stays within the damos limits and the cell type;
- maps for emission systems, diagnostics, rev/speed limiters, immobiliser
  and checksums are never touched, by name and by description.

This is a TEST: no tuner made exactly this file. It must be checked on the
dyno and the logger before the car is driven.
"""

from __future__ import annotations

import re
import sqlite3
import struct
from functools import lru_cache
from pathlib import Path
from statistics import median
from typing import Any, Callable

from . import damos as D
from . import damos_maps as M

PROFILES = ("stage1", "stage2")
MIN_OVERLAP = 0.5    # share of the customer damos' map names that a donor damos must also have
MIN_SHARE = 0.5      # share of the donor tunes (that have the map) which change it
MIN_DONORS = 2       # tunes that must change a map before it is changed
MAX_PAIRS = 40       # donor tunes read per request
PER_ORIGINAL = 2     # tunes per donor original (many versions of one car are not many opinions)

# never touched: emission systems, diagnostics/fault codes, rev/speed limiters, immobiliser, checksums
_BLOCK_NAME = re.compile(
    r"(?i)(dfc|dfes|dinh|dtc|fid_|^cd[a-z]|diag|obd|^mil|agr|egr|dpf|pflt|gpf|opf|ptflt|soot|rgn|regen|scr|udos|"
    r"udc|urea|adblue|nox|nsc|kat|cat|^doc|lsh|lsv|lsu|o2s|exh|nmax|n_max|nmot_?max|vmax|v_max|vfz_?max|spdlim|"
    r"revlim|ovrspd|overspd|immo|wfs|chk|crc|cs_|checks?um)")
_BLOCK_TEXT = re.compile(
    r"(?i)(abgasr|partikel|katalys|diagnos|fehler|sonde|harnstoff|adblue|drehzahlbegrenz|begrenzungsdrehzahl|"
    r"geschwindigkeitsbegrenz|hoechstgeschwindigkeit|höchstgeschwindigkeit|emission|recirculation|particulate|"
    r"catalyst|malfunction|nox|urea|regenerat|obd|wegfahrsperre|immobili|speed limit|rev limit|checksum|pruefsumme|"
    r"vmax|v-max|maximaldrehzahl|maximal zul|berdrehzahl|ueberdrehzahl|overspeed)")
_BLOCK_VERSION = re.compile(r"(?i)(egr|agr|dpf|fap|gpf|opf|adblue|scr|decat|de-cat|kat|cat ?off|lambda ?off|o2|nox|"
                            r"dtc|immo|nmax|vmax|off|anti ?-?lag|flat ?-?shift|no ?-?lift|map ?-?switch)")
_LIMITS = {"UBYTE": (0, 0xFF), "SBYTE": (-0x80, 0x7F), "UWORD": (0, 0xFFFF), "SWORD": (-0x8000, 0x7FFF),
           "ULONG": (0, 0xFFFFFFFF), "SLONG": (-0x80000000, 0x7FFFFFFF)}


def blocked(name: str, desc: str = "") -> bool:
    """A map this never changes (emission, diagnostics, limiters, immobiliser, checksums)."""

    return bool(_BLOCK_NAME.search(name) or _BLOCK_TEXT.search(desc or ""))


# ----- donors ----------------------------------------------------------------

@lru_cache(maxsize=64)
def _name_set(names_file: str) -> frozenset[str]:
    return frozenset(m[1] for m in D._names(names_file))


SKETCH_FILE = "sketches.json.gz"
_SKETCH_LIMIT = 1 << 26     # names whose hash is below this: about 1 in 64, the same sample in every damos
_SKETCHES: dict[str, Any] = {}


def _hash(name: str) -> int:
    import zlib

    return zlib.crc32(name.encode("latin-1", "replace"))


def sketches(store_root: Path, names_files: list[str]) -> dict[str, list[int]]:
    """A small fixed sample of each damos' map names (cached on disk): enough to tell the same ECU type."""

    import gzip
    import json

    path = Path(store_root) / D.CACHE_DIR / SKETCH_FILE
    key = str(path)
    if key not in _SKETCHES:
        try:
            _SKETCHES[key] = json.loads(gzip.decompress(path.read_bytes()))
        except (OSError, ValueError):
            _SKETCHES[key] = {}
    known = _SKETCHES[key]
    missing = [f for f in names_files if f not in known]
    for names_file in missing:
        try:
            known[names_file] = sorted({h for h in map(_hash, _name_set(names_file)) if h < _SKETCH_LIMIT})
        except (OSError, ValueError):
            known[names_file] = []
    if missing:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(json.dumps(known).encode()))
            tmp.replace(path)
        except OSError:
            pass
    return {f: known[f] for f in names_files}


def _overlap(target: dict[str, Any], other: dict[str, Any]) -> float:
    if not target.get("names") or not other.get("names"):
        return 0.0
    mine, theirs = _name_set(target["names"]), _name_set(other["names"])
    return len(mine & theirs) / max(1, len(mine))


def _overlaps(store_root: Path, target: dict[str, Any], others: list[dict[str, Any]]) -> dict[str, float]:
    """{damos path: share of the target's map names it has}; the sample first, exact only for likely ones."""

    files = [o["names"] for o in others if o.get("names")]
    if not target.get("names"):
        return {}
    sample = sketches(store_root, files + [target["names"]])
    mine = set(sample[target["names"]])
    out = {}
    for other in others:
        if not other.get("names"):
            continue
        theirs = sample[other["names"]]
        if len(mine) >= 30:  # a sample of hundreds of names: within a few percent of the exact share
            out[other["path"]] = len(mine.intersection(theirs)) / len(mine)
        else:  # a small damos: count all names
            out[other["path"]] = _overlap(target, other)
    return out


_ROWS: dict[tuple[str, str], tuple[float, list[tuple]]] = {}
ROWS_FRESH = 600  # seconds a read of the library's tunes is used again (the learner keeps adding tunes)


def _profile_rows(root: Path, profile: str) -> list[tuple]:
    """Every library tune of ``profile`` (one pass: original_sha256 has no index, an IN list rescans the table)."""

    import time

    key = (str(root), profile)
    hit = _ROWS.get(key)
    if hit is None or time.monotonic() - hit[0] > ROWS_FRESH:
        db = sqlite3.connect(f"file:{root / 'library.sqlite3'}?mode=ro", uri=True, timeout=60)
        try:
            rows = db.execute(
                "SELECT pair_id, project_sha256, original_sha256, profile, project_name, tuned_version_name, family_key "
                "FROM pairs WHERE profile = ?", (profile,)).fetchall()
        finally:
            db.close()
        hit = (time.monotonic(), rows)
        _ROWS[key] = hit
    return hit[1]


def donor_pairs(root: Path, target: dict[str, Any], items: list[dict[str, Any]], hits: dict[str, Any],
                profile: str, exclude: Callable[[dict[str, Any]], bool] = lambda row: False) -> list[dict[str, Any]]:
    """Library tunes of ``profile`` whose original has a damos of the same ECU type as ``target``."""

    by_path = {item["path"]: item for item in items}
    others = [by_path[p] for p in {hit["path"] for hit in hits.values()} if p in by_path]
    overlap = _overlaps(root, target, others)
    good = {sha: hit for sha, hit in hits.items() if overlap.get(hit["path"], 0.0) >= MIN_OVERLAP}
    if not good:
        return []
    rows = [r for r in _profile_rows(Path(root), profile) if r[2] in good]
    out, per_original = [], {}
    keys = ("pair_id", "project_sha256", "original_sha256", "profile", "project_name", "tuned_version_name", "family_key")
    for values in sorted(rows, key=lambda r: (-overlap[good[r[2]]["path"]], r[0])):
        row = dict(zip(keys, values))
        if exclude(row) or _BLOCK_VERSION.search(f"{row['project_name']} {row['tuned_version_name']}"):
            continue
        if per_original.get(row["original_sha256"], 0) >= PER_ORIGINAL:
            continue
        per_original[row["original_sha256"]] = per_original.get(row["original_sha256"], 0) + 1
        hit = good[row["original_sha256"]]
        row.update(damos=hit["path"], shift=hit["shift"], overlap=overlap[hit["path"]])
        out.append(row)
        if len(out) >= MAX_PAIRS:
            break
    return out


# ----- physical values ---------------------------------------------------------

def _conv(where: dict[str, Any]) -> tuple[float, float]:
    return M.to_physical(where.get("conv")) or (1.0, 0.0)


def _phys(data: bytes, where: dict[str, Any]) -> list[float] | None:
    raw = M.cells(data, where)
    if raw is None:
        return None
    factor, offset = _conv(where)
    return [factor * r + offset for r in raw]


def _axes(data: bytes, where: dict[str, Any]) -> list[list[float]]:
    return M.axis_values(data, where, where["order"])


def _change(original: bytes, tuned: bytes, where: dict[str, Any]) -> dict[str, Any] | None:
    before, after = _phys(original, where), _phys(tuned, where)
    if before is None or after is None:
        return None
    return {"columns": where["columns"], "rows": where["rows"], "axes": _axes(original, where),
            "before": before, "after": after, "offset0": _conv(where)[1] == 0}


CHANGES_VERSION = 1


def donor_changes(root: Path, row: dict[str, Any], wanted: set[str], store_root: Path) -> dict[str, Any]:
    """{name: change} of one donor tune, for the map names in ``wanted`` ({} when it cannot be read).

    Every changed map of a donor tune is cached on disk: reading the tune and
    its damos takes seconds, and the same donors serve many files.
    """

    import gzip
    import hashlib
    import json

    from .library import load_pair

    key = hashlib.sha1(f"{row['pair_id']}|{row['damos']}|{row['shift']}|{CHANGES_VERSION}".encode("utf-8", "replace")).hexdigest()
    cache = Path(store_root) / D.CACHE_DIR / f"changes_{key}.json.gz"
    try:
        stored = json.loads(gzip.decompress(cache.read_bytes()))
    except (OSError, ValueError):
        stored = None
    if stored is None:
        try:
            pair = load_pair(Path(root), row["pair_id"])
            d = M.details(row["damos"], store_root)
        except (OSError, ValueError, KeyError) + D._ZIP_ERRORS:
            return {}
        stored = {"names": sorted(d["characteristics"]), "changes": {}}
        for where in M.changed_characteristics(pair.original, pair.tuned, d, row["shift"]):
            change = _change(pair.original, pair.tuned, where)
            if change is not None:
                stored["changes"][where["name"]] = change
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(json.dumps(stored).encode()))
            tmp.replace(cache)
        except OSError:
            pass
    # a map counts as "known" to a donor when its damos has it
    out: dict[str, Any] = {"__located__": wanted.intersection(stored["names"])}
    for name, change in stored["changes"].items():
        if name in wanted:
            out[name] = change
    return out


# ----- carrying a change over ----------------------------------------------------

def _interp(points: list[float], x: float) -> tuple[int, int, float]:
    """(i, j, t): ``x`` lies between points[i] and points[j] at fraction t (clamped at the edges)."""

    if len(points) < 2 or x <= points[0]:
        return 0, 0, 0.0
    if x >= points[-1]:
        last = len(points) - 1
        return last, last, 0.0
    for k in range(1, len(points)):
        if x <= points[k]:
            a, b = points[k - 1], points[k]
            return k - 1, k, (x - a) / (b - a) if b != a else 0.0
    last = len(points) - 1
    return last, last, 0.0


def _field(change: dict[str, Any], ratio: bool) -> list[float]:
    out = []
    for b, a in zip(change["before"], change["after"]):
        if ratio:
            out.append(a / b if b else 1.0)
        else:
            out.append(a - b)
    return out


def _sample_field(change: dict[str, Any], field: list[float], axes: list[list[float]],
                  columns: int, rows: int) -> list[float] | None:
    """The donor's change field read at the customer's axis points."""

    src_axes = change["axes"]
    cols, rws = change["columns"], change["rows"]
    if (columns, rows) == (cols, rws) and (not axes or axes == src_axes):
        return field
    if not axes or len(axes) != len(src_axes) or any(not a for a in axes + src_axes):
        return None
    if any(sorted(a) != a for a in axes + src_axes):
        return None  # axis points must rise to be interpolated
    out = []
    for r in range(rows):
        for c in range(columns):
            i0, i1, tx = _interp(src_axes[0], axes[0][c])
            if len(axes) > 1:
                j0, j1, ty = _interp(src_axes[1], axes[1][r])
            else:
                j0 = j1 = 0
                ty = 0.0

            def at(i, j):
                return field[j * cols + i]

            top = at(i0, j0) * (1 - tx) + at(i1, j0) * tx
            bottom = at(i0, j1) * (1 - tx) + at(i1, j1) * tx
            out.append(top * (1 - ty) + bottom * ty)
    return out


def _to_raw(value: float, where: dict[str, Any]) -> float:
    factor, offset = _conv(where)
    raw = (value - offset) / factor if factor else value
    if where["dtype"] in _LIMITS:
        lo, hi = _LIMITS[where["dtype"]]
        return max(lo, min(hi, int(round(raw))))
    return raw


def _write(buffer: bytearray, where: dict[str, Any], values: list[float]) -> None:
    fmt = ("<" if where["order"] == "little" else ">") + M.FORMATS[where["dtype"]] * len(values)
    struct.pack_into(fmt, buffer, where["offset"], *values)


def carry_over(data: bytes, d: dict[str, Any], shift: int, donors: list[dict[str, Any]]) -> tuple[bytes, list[dict[str, Any]]]:
    """``data`` with every agreed map change of ``donors`` applied, and what was changed."""

    tuned = bytearray(data)
    report = []
    names = set()
    for donor in donors:
        names |= {n for n in donor if not n.startswith("__")}
    for name in sorted(names):
        item = d["characteristics"].get(name)
        if item is None or blocked(name, item.get("desc", "")):
            continue
        having = [donor for donor in donors if name in donor["__located__"]]
        changed = [donor[name] for donor in having if name in donor]
        if len(changed) < MIN_DONORS or len(changed) < MIN_SHARE * len(having):
            continue
        where = M.locate(data, name, d, shift)
        if where is None:
            continue
        mine = _phys(data, where)
        if mine is None:
            continue
        axes = _axes(data, where)
        ratio = all(c["offset0"] and all(b > 0 for b in c["before"]) for c in changed) and all(v > 0 for v in mine)
        fields = []
        for change in changed:
            if change["before"] == mine and (change["columns"], change["rows"]) == (where["columns"], where["rows"]):
                fields.append(("same", change["after"]))  # same calibration: the donor's own values
                continue
            sampled = _sample_field(change, _field(change, ratio), axes, where["columns"], where["rows"])
            if sampled is not None:
                fields.append(("field", sampled))
        if len(fields) < MIN_DONORS:
            continue
        new = []
        for k, value in enumerate(mine):
            guesses = []
            for kind, field in fields:
                if kind == "same":
                    guesses.append(field[k])
                elif ratio:
                    guesses.append(value * field[k])
                else:
                    guesses.append(value + field[k])
            target = median(guesses)
            low, high = item.get("lower"), item.get("upper")
            if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low < high:
                # damos limits are not always right (stock values above them occur): a limit
                # stops a change, it never moves a value past its stock value
                target = max(min(low, value), min(max(high, value), target))
            new.append(_to_raw(target, where))
        before = M.cells(data, where)
        if before is None or [float(x) for x in new] == [float(x) for x in before]:
            continue
        _write(tuned, where, new)
        changed_phys = _phys(bytes(tuned), where) or mine
        ups = [a / b - 1 for a, b in zip(changed_phys, mine) if b and a != b]
        report.append({"name": name, "desc": item.get("desc", ""), "offset": where["offset"], "size": where["size"],
                       "donors": len(fields), "of": len(having),
                       "change_pct": round(100 * median(ups), 1) if ups else 0.0})
    return bytes(tuned), report


# ----- the whole TEST ------------------------------------------------------------

def damos_tune(data: bytes, profile: str, *, root: Path, items: list[dict[str, Any]], hits: dict[str, Any],
               exclude: Callable[[dict[str, Any]], bool] = lambda row: False,
               log: Callable[[str], None] | None = None) -> dict[str, Any] | None:
    """A TEST tune of ``data`` by map name, or None when there is no damos or no fitting donor tune."""

    if profile not in PROFILES:
        return None
    found = D.find(data, items)
    if found is None:
        return None
    target, shift = found
    d = M.details(target["path"], root)
    rows = donor_pairs(root, target, items, hits, profile, exclude)
    if log:
        log(f"damos-TEST: {len(rows)} voorbeeldtunes van hetzelfde ECU-type")
    wanted = {n for n, c in d["characteristics"].items() if not blocked(n, c.get("desc", ""))}
    donors = [ch for ch in (donor_changes(root, row, wanted, root) for row in rows) if len(ch) > 1]
    if len(donors) < MIN_DONORS:
        return None
    tuned, report = carry_over(data, d, shift, donors)
    if not report:
        return None
    return {"tuned": tuned, "maps": report, "damos": D.label(target), "epk": target["epk"],
            "donor_tunes": len(donors), "donor_projects": sorted({r["project_name"] for r in rows})[:20],
            "donor_families": [r["family_key"] for r in rows], "profile": profile}


def load_hits(root: Path) -> dict[str, Any]:
    return D.library_damos(Path(root))


_LOADED: dict[str, tuple[tuple[int, int, int], Any]] = {}


def _loaded(path: Path, loader: Callable[[Path], Any]) -> Any:
    """``loader(path)``, read again only when the file changed."""

    try:
        stat = path.stat()
        stamp = stat.st_mtime_ns, stat.st_size, stat.st_ino
    except OSError:
        return None
    hit = _LOADED.get(str(path))
    if hit is None or hit[0] != stamp:
        hit = (stamp, loader(path))
        _LOADED[str(path)] = hit
    return hit[1]


def _index_items(path: Path) -> list[dict[str, Any]]:
    import gzip
    import json

    data = json.loads(gzip.decompress(path.read_bytes()))
    return [e for e in data.get("items", []) if not e.get("skip")] if data.get("version") == D.INDEX_VERSION else []


def _family(package, donor_families: list[str], size: int) -> dict[str, Any]:
    """The checksum family: the donors' most common ECU family of this file size."""

    from collections import Counter

    labels = Counter(key.rpartition("|")[0] for key in donor_families if key)
    label = labels.most_common(1)[0][0] if labels else "DAMOS"
    key = f"{label}|{size}"
    for family in package["families"]:
        if family["family_key"] == key:
            return family
    return {"family_key": key, "ecu_type": label, "integrity": {"reference_checksum_states": []}}


def as_result(data: bytes, profile_name: str, package, contracts, refused):
    """The damos TEST as a generation result (or None): the last try before "no TEST possible"."""

    import hashlib

    from .generate import GenerationResult, _integrity
    from .maps import store_root_of
    from .ols_versions import profile_label

    if profile_name not in PROFILES:
        return None
    root = store_root_of(package, require_maps=False)
    if root is None:
        return None
    items = _loaded(root / D.INDEX_FILE, _index_items)
    hits = _loaded(root / D.LIBRARY_FILE, lambda p: D.library_damos(p.parent))
    if not items or not hits:
        return None
    found = damos_tune(data, profile_name, root=root, items=items, hits=hits)
    if found is None:
        return None
    family = _family(package, found["donor_families"], len(data))
    output = found["tuned"]
    changes = [{"start": m["offset"], "end": m["offset"] + m["size"], "kind": "damos_name", "method": "damos-kaartnaam",
                "changed_bytes": sum(1 for a, b in zip(data[m["offset"]:m["offset"] + m["size"]],
                                                       output[m["offset"]:m["offset"] + m["size"]]) if a != b),
                "changed_cells": None, "map": m["name"], "label": f"{m['name']} {m['change_pct']:+.1f}%"}
               for m in found["maps"]]
    notes = [f"TEST: {profile_label(profile_name)} is voor dit bestand niet bewezen ({refused.message}) Ook ruimer "
             "gezocht was er geen gelijkend voorbeeld. Deze TEST is op kaartnaam gemaakt via de damos: wat de meeste "
             "echte tunes van hetzelfde ECU-type veranderen, is hier op dezelfde kaarten gezet. Emissie, diagnose, "
             "toerental- en snelheidsbegrenzers en immo zijn niet aangeraakt. Eerst op de auto testen en loggen.",
             summary(found)]
    return GenerationResult(
        output=output, family_key=family["family_key"], variant_key=f"damos:{found['epk'][:60]}",
        profile=profile_name, package_id=package["package_id"], input_sha256=hashlib.sha256(data).hexdigest(),
        output_sha256=hashlib.sha256(output).hexdigest(), changes=changes,
        allowed_ranges=[(c["start"], c["end"]) for c in changes],
        identity={"family": family.get("ecu_type") or family["family_key"], "variant": f"damos:{found['epk'][:60]}",
                  "damos": found["damos"], "donor_tunes": found["donor_tunes"]},
        evidence_level="TEST", integrity=_integrity(family, contracts), notes=notes)


def summary(result: dict[str, Any], limit: int = 15) -> str:
    maps = sorted(result["maps"], key=lambda m: -abs(m["change_pct"]))
    shown = "; ".join(f"{m['name']} {m['change_pct']:+.1f}% ({m['donors']}/{m['of']})" for m in maps[:limit])
    more = f" en {len(maps) - limit} meer" if len(maps) > limit else ""
    return (f"TEST op kaartnaam via damos {result['damos']}: {len(maps)} kaarten veranderd, op basis van "
            f"{result['donor_tunes']} echte tunes van hetzelfde ECU-type. {shown}{more}.")


__all__ = ["blocked", "damos_tune", "donor_pairs", "carry_over", "summary", "load_hits"]
