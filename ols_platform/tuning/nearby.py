"""TEST tunes for a file that looks like no example as a whole, while its maps do.

The user, 17 Dec 2026: make as many TEST tunes as possible, engine and gearbox, for cars the library has no such
tune of. Measured on 150 engine and 75 gearbox originals: most refusals of Pop & Bang, Launch Control, Start/Stop
and the gearbox tunes say 'no similar original'. Two files are compared as a whole there; another read-out form,
other program code or an encrypted gearbox file then looks 0-30 % alike although the maps are the same.

This route looks only in and around the changes of every example. A change is placed where unique data on both
sides of it names the same place and the factory bytes are identical; all in the order of the example, at least
``MIN_COVERAGE`` of it, and the surroundings at least ``MIN_ALIKE`` alike. Measured on 533 hidden real tunes: where
both change the same cells the direction is right in all but 3; 40 (24 of them gearbox Stage 1) change other maps
than the hidden tune does. Always a TEST, never on a file that is tuned already.

To try 14,000 examples in a moment the places are looked up through an index on disk (``<store>/nearby``), read as
memory maps: it takes no start-up time and the worker processes share it. Without the index there is no such TEST.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

try:
    import numpy as np
except ImportError:  # pragma: no cover - without numpy there is no such TEST
    np = None

FOLDER = "nearby"
VERSION = 2
GRAM = 12               # bytes that name a place
NEAR = 400              # looked for at most this far from a change
STEP = 4
KEPT = 4                # places kept per side: the nearest that are unique in the example's original
JOIN = 64               # changes this close together are placed as one
MAX_EDITS = 1500        # more separate changes is other content, not a tune
MIN_COVERAGE = 0.9      # as every other TEST
MIN_ALIKE = 0.8         # in and around the changes, as Stage 1+
MIN_BYTES = 16          # tunes of a few values most often sat elsewhere in the real tune (Start/Stop is a switch)
LOOKED_AT = 40          # best candidates whose original is read back
ENGINE = ("pop_bang", "launch_control", "start_stop_off")
GEARBOX = ("stage1", "stage2", "stage3", "launch_control")
PLUS = "stage1#plus"

# what never comes along: switched off emission systems and fault codes, rev and speed limits, rejected files, and
# tunes with their own program code (map switching, no-lift-shift): code of one software does not run in another
_NEVER = re.compile(r"(?i)[dgo]pf|\bfap\b|egr|agr\b|ad ?blue|\bscr\b|decat|de-cat|\bcat|\bkat|lambda|dtc|\bp[02]\d{3}|"
                    r"n-?max|v-?max|limiter|hard ?cut|popcorn|\brev\b|"
                    r"patch|multi ?-?map|switch|\bnls\b|anti ?-?lag|no ?lift|flat ?-?shift|max ?rpm|(?<!\d)[67]\d{3}(?!\d)|bad.?file")
_NOT_ONLY_LAUNCH = re.compile(r"(?i)tq|torq|shift|clutch|schalt|drehmoment")


def _is_code(before: bytes, after: bytes) -> bool:
    """Something written into empty space of the file: program code, not a map."""

    return len(before) >= 48 and len(set(before)) == 1 and before[0] in (0x00, 0xFF, 0xC3) and len(set(after)) > 24


def allowed(name: str | None, profile: str) -> bool:
    name = name or ""
    if _NEVER.search(name.replace("_", " ")):
        return False
    return not (profile == "launch_control" and not name.startswith("afgeleid:") and _NOT_ONLY_LAUNCH.search(name))


# ----- places ----------------------------------------------------------------------------------------------
def _hashes(data: bytes):
    """One number per position for the GRAM bytes that start there."""

    n = len(data)
    if n < GRAM:
        return np.zeros(0, np.uint64)
    words = np.empty(n - 7, np.uint64)
    for k in range(8):
        count = (n - k) // 8
        words[k::8] = np.frombuffer(data, "<u8", count, k)
    second = words[4:] * np.uint64(0x9E3779B97F4A7C15)
    return (words[:-4] * np.uint64(0xC2B2AE3D27D4EB4F)) ^ second ^ (second >> np.uint64(29))


def _only_place(hashes, wanted):
    """Position of each wanted number in ``hashes``; -1 when it is not there or there more than once."""

    if not len(hashes) or not len(wanted):
        return np.full(len(wanted), -1, np.int64)
    mask = np.zeros(1 << 22, bool)
    mask[(wanted >> np.uint64(42)).astype(np.int64)] = True
    at = np.flatnonzero(mask[(hashes >> np.uint64(42)).astype(np.int64)])
    found = hashes[at]
    order = np.argsort(found, kind="stable")
    found, at = found[order], at[order]
    low, high = np.searchsorted(found, wanted, "left"), np.searchsorted(found, wanted, "right")
    out = np.full(len(wanted), -1, np.int64)
    once = high - low == 1
    out[once] = at[low[once]]
    return out


def _clusters(edits: list[tuple[int, bytes, bytes]]) -> list[list[int]]:
    """[start, end, first edit, last edit + 1] of changes placed together."""

    out: list[list[int]] = []
    for i, (start, before, _after) in enumerate(edits):
        if out and start - out[-1][1] <= JOIN:
            out[-1][1], out[-1][3] = start + len(before), i + 1
        else:
            out.append([start, start + len(before), i, i + 1])
    return out


def describe(original: bytes, hashes, edits: list[tuple[int, bytes, bytes]]) -> dict[str, Any]:
    """The places on both sides of every group of changes that are unique in the original."""

    groups = _clusters(edits)
    top = len(hashes)
    sides = []
    for start, end, _a, _b in groups:
        sides.append([p for p in range(start - GRAM, start - NEAR, -STEP) if 0 <= p < top])
        sides.append([p for p in range(end, end + NEAR, STEP) if p < top])
    flat = np.array([p for side in sides for p in side], np.int64)
    single = _only_place(hashes, hashes[flat]) == flat if len(flat) else np.zeros(0, bool)
    names, places, k = np.zeros((len(sides), KEPT), np.uint64), np.full((len(sides), KEPT), -1, np.int32), 0
    for i, side in enumerate(sides):
        kept = 0
        for j, p in enumerate(side):
            if kept < KEPT and single[k + j] and len(set(original[p:p + GRAM])) >= 5:
                names[i, kept], places[i, kept] = hashes[p], p
                kept += 1
        k += len(side)
    return {"groups": np.array([g[:2] for g in groups], np.int32).reshape(-1, 2),
            "left": names[0::2], "left_at": places[0::2], "right": names[1::2], "right_at": places[1::2],
            "start": np.array([e[0] for e in edits], np.int32), "length": np.array([len(e[1]) for e in edits], np.int32),
            "group": np.array([g for g, c in enumerate(groups) for _ in range(c[2], c[3])], np.int32),
            "before": np.frombuffer(b"".join(e[1] for e in edits), np.uint8),
            "after": np.frombuffer(b"".join(e[2] for e in edits), np.uint8)}


# ----- the index -------------------------------------------------------------------------------------------
_PER_GROUP = ("groups", "left", "left_at", "right", "right_at")
_PER_EDIT = ("start", "length", "group")
_PER_BYTE = ("before", "after")


def _rows(root: Path) -> list[list[Any]]:
    """[kind, pair, original, tuned, family, name] of every example that may be used, by kind."""

    from .audit import rejected
    from .choices import is_gearbox, pops_on_diesel
    from .naming import known_names, named_family
    from .package import is_named_label
    from .stage_plus import is_plus

    names, refused, seen, out = known_names(root), rejected(root), set(), []
    wanted = tuple(dict.fromkeys(ENGINE + GEARBOX))
    db = sqlite3.connect(f"file:{(root / 'library.sqlite3').as_posix()}?mode=ro", uri=True, timeout=60)
    try:
        rows = db.execute("SELECT pair_id, original_sha256, tuned_sha256, family_key, profile, tuned_version_name FROM "
                          f"pairs WHERE profile IN ({','.join('?' * len(wanted))}) ORDER BY pair_id", wanted).fetchall()
        # the very same original in a project that does name the ECU: 68,042 examples of projects without a type
        # (18 Dec 2026); a gearbox among them counted as an engine and its Stage 1 was left out
        twins: dict[str, set[str]] = {}
        for sha, family in db.execute("SELECT DISTINCT original_sha256, family_key FROM pairs"):
            if is_named_label(family.rpartition("|")[0]):
                twins.setdefault(sha, set()).add(family)
    finally:
        db.close()
    for pair_id, sha, tuned, family, profile, name in rows:
        family = named_family(family, sha, names)
        same = twins.get(sha)
        if same and not is_named_label(family.rpartition("|")[0]) and len({is_gearbox(f) for f in same}) == 1:
            family = min(same)
        gearbox = is_gearbox(family)
        if profile not in (GEARBOX if gearbox else ENGINE) or pair_id in refused or (sha, tuned) in seen \
                or not allowed(name, profile) or pops_on_diesel(profile, family):
            continue
        seen.add((sha, tuned))
        kinds = [("tcu:" if gearbox else "ecu:") + profile]
        if gearbox and profile in ("stage1", "stage2") and is_plus(name):
            kinds.append("tcu:" + PLUS)
        out.extend([kind, pair_id, sha, tuned, family, name or ""] for kind in kinds)
    return sorted(out, key=lambda r: (r[0], r[1]))


def _describe_pairs(job: tuple[str, list[str]]) -> list[tuple[str, dict[str, Any] | None]]:
    """The records of examples with one original (in a worker process)."""

    from .library import load_pair
    from .package import known_pair_edits
    from .transfer import is_foreign_field

    root, pair_ids = job
    out, hashes = [], None
    for pair_id in pair_ids:
        try:
            pair = load_pair(Path(root), pair_id)
        except (OSError, ValueError, KeyError):
            out.append((pair_id, None))
            continue
        edits = [(e[0], bytes.fromhex(e[1]), bytes.fromhex(e[2])) for e in known_pair_edits(pair)]
        edits = [e for e in edits if len(e[1]) == len(e[2]) and not is_foreign_field(*e)]
        if not edits or len(edits) > MAX_EDITS or any(_is_code(b, a) for _s, b, a in edits):
            out.append((pair_id, None))
            continue
        hashes = _hashes(pair.original) if hashes is None else hashes
        out.append((pair_id, dict(describe(pair.original, hashes, edits), size=len(pair.original))))
    return out


def build(root: Path | str, *, workers: int = 8, say: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Make or bring up to date the index; examples that were in it are taken over."""

    if np is None:
        return {"status": "no_numpy"}
    root, say, started = Path(root), say or (lambda text: None), time.time()
    rows = _rows(root)
    stamp = hashlib.sha256(json.dumps([VERSION, rows]).encode()).hexdigest()[:16]
    old = load(root)
    if old is not None and old.stamp == stamp:
        return {"status": "up_to_date", "examples": len(rows)}
    have = {} if old is None else {r[1]: i for i, r in enumerate(old.rows)}
    records: dict[str, dict[str, Any] | None] = {p: old.record(i) for p, i in have.items()}
    for pair_id in (old.unusable if old is not None else ()):
        records[pair_id] = None
    todo: dict[str, list[str]] = {}
    for _kind, pair_id, sha, *_rest in rows:
        if pair_id not in records and pair_id not in todo.setdefault(sha, []):
            todo[sha].append(pair_id)
    jobs = [(str(root), ids) for ids in todo.values() if ids]
    say(f"Index voor TEST-tunes: {len(rows)} voorbeelden, {sum(len(j[1]) for j in jobs)} nieuw…")
    if len(jobs) < 20 or workers < 2:
        done = map(_describe_pairs, jobs)
        records.update(item for part in done for item in part)
    else:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(workers) as pool:
            for part in pool.map(_describe_pairs, jobs, chunksize=8):
                records.update(part)
    used = [r for r in rows if records.get(r[1]) is not None]
    folder = root / FOLDER / stamp
    making = root / FOLDER / f"{stamp}.nieuw"
    shutil.rmtree(making, ignore_errors=True)
    making.mkdir(parents=True, exist_ok=True)
    found = [records[r[1]] for r in used]
    for key in _PER_GROUP + _PER_EDIT + _PER_BYTE:
        empty = {"groups": np.zeros((0, 2), np.int32), "left": np.zeros((0, KEPT), np.uint64)}
        np.save(making / f"{key}.npy", np.concatenate([f[key] for f in found]) if found else empty.get(key, np.zeros(0)))
    for key, of in (("group_from", "groups"), ("edit_from", "start"), ("byte_from", "before")):
        np.save(making / f"{key}.npy", np.cumsum([0] + [len(f[of]) for f in found], dtype=np.int64))
    info = {"version": VERSION, "stamp": stamp, "rows": used, "sizes": [int(f["size"]) for f in found],
            "unusable": sorted({r[1] for r in rows} - {r[1] for r in used})}
    (making / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    if not folder.exists():
        making.rename(folder)
    pointer = root / FOLDER / "actief.tmp"
    pointer.write_text(stamp, encoding="utf-8")
    os.replace(pointer, root / FOLDER / "actief.txt")
    return {"status": "made", "examples": len(used), "unusable": len(info["unusable"]),
            "new": sum(len(j[1]) for j in jobs), "seconds": round(time.time() - started, 1)}


class Index:
    def __init__(self, folder: Path) -> None:
        info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
        if info["version"] != VERSION:
            raise ValueError("andere versie")
        self.stamp, self.rows, self.sizes, self.unusable = info["stamp"], info["rows"], info["sizes"], info["unusable"]
        for key in _PER_GROUP + _PER_EDIT + _PER_BYTE + ("group_from", "edit_from", "byte_from"):
            setattr(self, key, np.load(folder / f"{key}.npy", mmap_mode="r"))
        self.kinds: dict[str, tuple[int, int]] = {}
        for i, row in enumerate(self.rows):  # sorted by kind
            first, _last = self.kinds.get(row[0], (i, i))
            self.kinds[row[0]] = (first, i + 1)

    def record(self, i: int) -> dict[str, Any]:
        g, e, b = (slice(int(a[i]), int(a[i + 1])) for a in (self.group_from, self.edit_from, self.byte_from))
        out = {k: np.array(getattr(self, k)[g]) for k in _PER_GROUP}
        out.update({k: np.array(getattr(self, k)[e]) for k in _PER_EDIT})
        out.update({k: np.array(getattr(self, k)[b]) for k in _PER_BYTE})
        return dict(out, size=self.sizes[i])

    def edits(self, i: int) -> list[tuple[int, bytes, bytes, int]]:
        """(start, before, after, group) of example ``i``."""

        e, b = slice(int(self.edit_from[i]), int(self.edit_from[i + 1])), slice(int(self.byte_from[i]),
                                                                                int(self.byte_from[i + 1]))
        before, after, at, out = self.before[b].tobytes(), self.after[b].tobytes(), 0, []
        for start, length, group in zip(self.start[e].tolist(), self.length[e].tolist(), self.group[e].tolist()):
            out.append((start, before[at:at + length], after[at:at + length], group))
            at += length
        return out


_LOADED: dict[str, Any] = {}


def load(root: Path | str | None) -> Index | None:
    """The index in use, or None; a newer one is picked up by itself."""

    if np is None or root is None:
        return None
    try:
        stamp = (Path(root) / FOLDER / "actief.txt").read_text(encoding="utf-8").strip()
        held = _LOADED.get(str(root))
        if held is None or held.stamp != stamp:
            held = _LOADED[str(root)] = Index(Path(root) / FOLDER / stamp)
        return held
    except (OSError, ValueError, KeyError):
        return None


# ----- looking up ------------------------------------------------------------------------------------------
def _shifts(index: Index, data: bytes, first: int, last: int):
    """Per group of changes of the examples first..last: how far it moved in ``data``; ``far`` when the two sides
    do not name the same place."""

    g = slice(int(index.group_from[first]), int(index.group_from[last]))
    hashes = _hashes(data)
    far = np.iinfo(np.int64).min
    found = []
    for names, places in ((index.left[g], index.left_at[g]), (index.right[g], index.right_at[g])):
        names, places = np.asarray(names), np.asarray(places)
        wanted, back = np.unique(names, return_inverse=True)
        here = _only_place(hashes, wanted)[back.reshape(names.shape)]
        good = (here >= 0) & (places >= 0)
        column = good.argmax(axis=1)
        row = np.arange(len(names))
        found.append(np.where(good[row, column], here[row, column] - places[row, column], far))
    return np.where(found[0] == found[1], found[0], far), far


def places(index: Index, data: bytes, kind: str, skip: set[str] = frozenset(), least: float = MIN_COVERAGE,
           ) -> list[dict[str, Any]]:
    """The examples of ``kind`` of which at least ``least`` (of the bytes) has a proven place in ``data``."""

    if kind not in index.kinds:
        return []
    first, last = index.kinds[kind]
    shift, far = _shifts(index, data, first, last)
    g0, e0, e1 = int(index.group_from[first]), int(index.edit_from[first]), int(index.edit_from[last])
    shift, named = _unnamed(index, shift, far, first, last, len(data))
    length = np.asarray(index.length[e0:e1]).astype(np.int64)
    example = np.repeat(np.arange(last - first), np.diff(index.edit_from[first:last + 1]))
    group = np.asarray(index.group[e0:e1]) + np.asarray(index.group_from[first:last])[example] - g0
    total = np.bincount(example, length, last - first)
    placed = np.bincount(example, length * (shift[group] != far), last - first)
    out = []
    for n in np.flatnonzero(placed >= least * np.maximum(total, 1)).tolist():
        i = first + n
        if index.rows[i][2] in skip:
            continue
        own = shift[int(index.group_from[i]) - g0:int(index.group_from[i + 1]) - g0].tolist()
        sure = named[int(index.group_from[i]) - g0:int(index.group_from[i + 1]) - g0].tolist()
        done, missing, end, size, changed, unnamed = [], [], 0, 0, 0, 0
        for start, before, after, at in index.edits(i):
            here = -1 if own[at] == far else start + own[at]
            if here >= end and data[here:here + len(before)] == before:
                done.append((start, here, before, after))
                end = here + len(before)
                size += len(before)
                unnamed += 0 if sure[at] else len(before)
                changed += sum(a != b for a, b in zip(before, after))
            else:
                missing.append({"start": start, "length": len(before)})
        share = size / total[n]
        if share < least or (kind != "ecu:start_stop_off" and changed < MIN_BYTES):
            continue
        out.append({"example": i, "coverage": float(share), "placed": done, "missing": missing,
                    "unnamed": unnamed / max(1, size)})
    return sorted(out, key=lambda f: (-f["coverage"], f["unnamed"]))


def _unnamed(index: Index, shift, far: int, first: int, last: int, size: int):
    """Groups of changes that no unique data names get the place of the nearest group of their example that is
    named, and the same place when none is and the file has the example's size. A gearbox holds its maps three
    times over, byte for byte: nothing around them is unique (Audi A3 DQ200 0CW300041Q, 18 Dec 2026: all 17 groups
    of a real Stage 1 stood on identical factory bytes at the same place and none was found). The factory bytes
    must still be identical there, and the surroundings alike. Returns (shifts, which were named)."""

    named = shift != far
    if named.all():
        return shift, named
    g0 = int(index.group_from[first])
    counts = np.diff(np.asarray(index.group_from[first:last + 1]).astype(np.int64))
    example = np.repeat(np.arange(last - first), counts)
    at = np.arange(len(shift))
    before = np.maximum.accumulate(np.where(named, at, -1))
    after = np.minimum.accumulate(np.where(named, at, len(shift))[::-1])[::-1]
    safe_b, safe_a = np.maximum(before, 0), np.minimum(after, len(shift) - 1)
    ok_b = (before >= 0) & (example[safe_b] == example)
    ok_a = (after < len(shift)) & (example[safe_a] == example)
    nearer_b = ok_b & (~ok_a | (at - before <= after - at))
    same_size = (np.asarray(index.sizes[first:last], np.int64) == size)[example]
    filled = np.where(nearer_b, shift[safe_b], np.where(ok_a, shift[safe_a], np.where(same_size, 0, far)))
    return np.where(named, shift, filled), named


def kind_of(profile: str, gearbox: bool) -> str | None:
    if profile not in ((*GEARBOX, PLUS) if gearbox else ENGINE):
        return None
    return ("tcu:" if gearbox else "ecu:") + profile


def make(data: bytes, profile: str, package, gearbox: bool, skip: set[str] = frozenset()) -> dict[str, Any] | None:
    """The TEST as a transfer result, or None. Of several the one nearest to the middle of the others."""

    from .stage_plus import surroundings
    from .transfer import OUTLIER_CELLS, against_others, library_original, store_root_of

    kind = kind_of(profile, gearbox)
    root = store_root_of(package)
    index = load(root)
    if index is None or kind is None:
        return None
    entries = {e["original_sha256"]: e for e in package.fingerprints()}
    sha = hashlib.sha256(data).hexdigest()
    pool, seen = [], set()
    for found in places(index, data, kind, {*skip, sha})[:LOOKED_AT]:
        _kind, _pair, original_sha, tuned_sha, _family, _name = index.rows[found["example"]]
        if original_sha not in entries or tuned_sha in seen:
            continue
        seen.add(tuned_sha)
        try:
            original = library_original(root, original_sha)
        except OSError:
            continue
        edits = [[start, before.hex(), after.hex()] for start, _here, before, after in found["placed"]]
        alike = surroundings(original, data, edits, [p[1] for p in found["placed"]])
        if alike < MIN_ALIKE:
            continue
        output = bytearray(data)
        for _start, here, _before, after in found["placed"]:
            output[here:here + len(after)] = after
        if all(bytes(output) != other["output"] for other in pool):
            pool.append(dict(found, alike=alike, output=bytes(output)))
    if not pool:
        return None
    most = max(p["coverage"] for p in pool)
    pool = [p for p in pool if p["coverage"] >= most - 0.02]
    compared = against_others(data, [p["output"] for p in pool])
    if compared is not None:
        keep = [i for i, c in enumerate(compared) if c["over"] < OUTLIER_CELLS] or range(len(pool))
        best = pool[min(keep, key=lambda i: (round(compared[i]["distance"], 4), -pool[i]["alike"], i))]
    else:
        best = max(pool, key=lambda p: (p["coverage"], p["alike"]))
    _kind, pair_id, original_sha, tuned_sha, _family, name = index.rows[best["example"]]
    entry = entries[original_sha]
    edits = [[s, b.hex(), a.hex(), "", ""] for s, b, a, _g in index.edits(best["example"])]
    return {
        "status": "ok", "output": best["output"], "missing": best["missing"], "coverage": best["coverage"],
        "pair": {"pair_id": pair_id, "project_name": entry.get("project", ""), "original_sha256": original_sha,
                 "tuned_sha256": tuned_sha, "tuned_version_name": name, "edits": edits},
        "integrity_fields": [], "attested": None, "attested_against_donor": False,
        "output_sha256": hashlib.sha256(best["output"]).hexdigest(),
        "unnamed": best["unnamed"],
        "donor": dict(entry, similarity=min(0.999, best["alike"]), around=True, same_offset_similarity=0.0,
                      nearby=len(pool), cross_size=entry["size"] != len(data)),
        "placed": [{"start": here, "end": here + len(after), "donor_start": start,
                    "how": "zelfde plek" if here == start else "verschoven",
                    "changed_bytes": sum(a != b for a, b in zip(before, after))}
                   for start, here, before, after in best["placed"]]}


def note(chosen: dict[str, Any]) -> str:
    return (f"TEST op kaartniveau: het bestand lijkt als geheel niet genoeg op een voorbeeld, maar {chosen['coverage']:.0%} "
            "van de wijzigingen staat op dezelfde fabriekswaarden"
            + (" en is van twee kanten bevestigd" if not chosen.get("unnamed") else
               f"; {chosen['unnamed']:.0%} daarvan is geplaatst naast de plekken die wel bevestigd zijn of op dezelfde "
               "plek als in het voorbeeld, omdat de omgeving meermaals in het bestand staat") + ". De gelijkenis "
            f"({chosen['donor']['similarity']:.1%}) is gemeten in en rond de aangepaste plekken, niet over het hele "
            "bestand. Eerst op de auto testen.")
